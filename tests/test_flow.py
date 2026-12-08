"""Сквозные тесты: преподаватель → банк → студенты → тест → прохождение → результаты."""
import os
import re
import tempfile
from datetime import timedelta
from pathlib import Path


import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.database import SessionLocal
from app.models import Attempt, Option, Question
from app.parser import parse_text

SAMPLE = (Path(__file__).parent.parent / "examples" / "cm3305_sample.txt").read_text(encoding="utf-8")


def cm_bank_id():
    from app.models import Bank
    db = SessionLocal()
    bid = db.query(Bank).filter_by(title="CM 3305").one().id
    db.close()
    return bid


def csrf(client, url):
    html = client.get(url).text
    m = re.search(r'name="csrf" value="([^"]+)"', html)
    assert m, f"нет csrf на {url}"
    return m.group(1)


def login(client, lg, pw):
    tok = csrf(client, "/login")
    return client.post("/login", data={"login": lg, "password": pw, "csrf": tok})


@pytest.fixture(scope="module")
def teacher():
    with TestClient(app) as c:
        r = login(c, "admin", "admin")
        assert r.url.path == "/admin"
        yield c


def test_parser_basic():
    res = parse_text(SAMPLE)
    assert len(res.questions) == 10 and not res.errors
    assert res.questions[0].topic == "Нелинейные уравнения"
    assert res.questions[1].options[0] == "2"


def test_parser_errors():
    res = parse_text("<question>Без вариантов\n<question>Один\n<variant>a\n<QUESTION 3>Ок\n<Variant>x\n<variant>y")
    assert len(res.questions) == 1 and len(res.errors) == 2
    assert parse_text("просто текст").errors


def test_csrf_required(teacher):
    r = teacher.post("/admin/banks", data={"title": "X"})
    assert r.status_code == 400


def test_full_flow(teacher):
    t = teacher
    tok = csrf(t, "/admin/banks")
    r = t.post("/admin/banks", data={"title": "CM 3305", "csrf": tok})
    bid = int(r.url.path.rsplit("/", 1)[1])
    tok = csrf(t, f"/admin/banks/{bid}")
    r = t.post(f"/admin/banks/{bid}/import", data={"csrf": tok, "mode": "append"},
               files={"file": ("bank.txt", SAMPLE.encode("cp1251", errors="ignore") if False else SAMPLE.encode(), "text/plain")})
    assert "добавлено в банк: <b>10</b>" in r.text

    # студенты списком
    tok = csrf(t, "/admin/users")
    r = t.post("/admin/users/import", data={"csrf": tok, "default_group": "DS-2401",
                                            "lines": "Алданов Ерболат\nСейткали Айгерим;DS-2402\nПетров Пётр;DS-2401;petrov;pw1234"})
    assert "aldanov.e" in r.text and "seitkali.a" in r.text
    pw = re.search(r"aldanov\.e</b></div>\s*<div class=\"l\">пароль: <b>(\w+)</b>", r.text).group(1)

    # тест только для DS-2401, 5 вопросов, 10 минут, код доступа
    tok = csrf(t, "/admin/tests/new")
    r = t.post("/admin/tests/new", data={"csrf": tok, "title": "РК-1", "bank_id": bid, "mode": "exam",
                                         "num_questions": 5, "time_limit": 10, "max_attempts": 1,
                                         "groups": "DS-2401", "access_code": "777", "is_active": "1",
                                         "shuffle_options": "1", "topic": ""})
    assert "РК-1" in r.text

    with TestClient(app) as s, TestClient(app) as s2:
        assert login(s, "aldanov.e", pw).url.path == "/home"
        home = s.get("/home").text
        assert "РК-1" in home
        tid = int(re.search(r"/tests/(\d+)/start", home).group(1))

        # другая группа тест не видит
        login(s2, "petrov", "pw1234")
        assert "РК-1" in s2.get("/home").text
        # (petrov в DS-2401 — видит); проверим неверный код
        tok2 = csrf(s2, "/home")
        r = s2.post(f"/tests/{tid}/start", data={"csrf": tok2, "code": "000"})
        assert "Неверный код" in r.text

        tok = csrf(s, "/home")
        r = s.post(f"/tests/{tid}/start", data={"csrf": tok, "code": "777"})
        aid = int(re.search(r"/attempt/(\d+)/", str(r.url)).group(1))
        assert "Вопрос 1 из 5" in r.text and 'id="timer"' in r.text

        # отвечаем: на 1–3 правильно, 4 неправильно, 5 пропускаем
        db = SessionLocal()
        att = db.get(Attempt, aid)
        for it in att.items[:4]:
            opts = it.question.options
            choice = next(o for o in opts if o.is_correct) if it.position <= 3 else next(o for o in opts if not o.is_correct)
            tok = csrf(s, f"/attempt/{aid}/q/{it.position}")
            s.post(f"/attempt/{aid}/q/{it.position}", data={"csrf": tok, "option": choice.id, "go": "next"})
        db.close()

        # чужой вариант ответа не принимается
        tok = csrf(s, f"/attempt/{aid}/q/5")
        s.post(f"/attempt/{aid}/q/5", data={"csrf": tok, "option": 999999, "go": "finish"})
        r = s.get(f"/attempt/{aid}/confirm")
        assert "Без ответа" in r.text and ">5<" in r.text

        # чужая попытка недоступна
        assert s2.get(f"/attempt/{aid}/q/1").status_code == 404

        tok = csrf(s, f"/attempt/{aid}/confirm")
        r = s.post(f"/attempt/{aid}/finish", data={"csrf": tok})
        assert "60.0%" in r.text and "3 из 5" in r.text and "C-" in r.text
        assert "Разбор ответов по этому тесту преподаватель не открывал" in r.text

        # повторно начать нельзя
        assert "Попытки исчерпаны" in s.get("/home").text
        r = s.post(f"/tests/{tid}/start", data={"csrf": tok, "code": "777"})
        assert "Попытки исчерпаны" in r.text

    # результаты у преподавателя
    r = t.get(f"/admin/tests/{tid}/results")
    assert "Алданов Ерболат" in r.text and "60.0" in r.text and "Анализ вопросов" in r.text
    x = t.get(f"/admin/tests/{tid}/results.xlsx")
    assert x.status_code == 200 and x.content[:2] == b"PK"
    from openpyxl import load_workbook
    import io
    ws = load_workbook(io.BytesIO(x.content)).active
    assert ws["B5"].value == "Алданов Ерболат" and ws["J5"].value == 60.0 and ws["K5"].value == "C-"
    assert "60.0%" in t.get(f"/admin/attempts/{aid}").text

    # исправление ключа пересчитывает результат: сделаем правильным неверный ответ на вопрос 4
    db = SessionLocal()
    it4 = db.get(Attempt, aid).items[3]
    qid, chosen = it4.question_id, it4.selected_option_id
    q = db.get(Question, qid)
    form = {"csrf": csrf(t, f"/admin/questions/{qid}"), "text": q.text, "topic": q.topic,
            "correct": f"opt_{chosen}"}
    for o in q.options:
        form[f"opt_{o.id}"] = o.text
    db.close()
    t.post(f"/admin/questions/{qid}", data=form)
    db = SessionLocal()
    assert db.get(Attempt, aid).score == 4
    db.close()

    # нельзя удалить использованный вопрос; можно аннулировать попытку
    r = t.post(f"/admin/questions/{qid}/delete", data={"csrf": csrf(t, f"/admin/questions/{qid}")})
    assert "удалить его нельзя" in r.text
    r = t.post(f"/admin/attempts/{aid}/delete", data={"csrf": csrf(t, f"/admin/tests/{tid}/results")})
    assert "аннулирована" in r.text


def test_training_and_timeout(teacher):
    t = teacher
    bid = cm_bank_id()
    tok = csrf(t, "/admin/tests/new")
    t.post("/admin/tests/new", data={"csrf": tok, "title": "Тренировка", "bank_id": bid, "mode": "training",
                                     "num_questions": 3, "time_limit": 1, "max_attempts": 0, "is_active": "1",
                                     "topic": "Численное интегрирование"})
    with TestClient(app) as s:
        login(s, "petrov", "pw1234")
        home = s.get("/home").text
        tid = int(re.search(r"Тренировка.*?/tests/(\d+)/start", home, re.S).group(1))
        r = s.post(f"/tests/{tid}/start", data={"csrf": csrf(s, "/home")})
        aid = int(re.search(r"/attempt/(\d+)/", str(r.url)).group(1))
        db = SessionLocal()
        att = db.get(Attempt, aid)
        assert all(i.question.topic == "Численное интегрирование" for i in att.items)
        it = att.items[0]
        wrong = next(o for o in it.question.options if not o.is_correct)
        right = next(o for o in it.question.options if o.is_correct)
        db.close()
        r = s.post(f"/attempt/{aid}/q/1", data={"csrf": csrf(s, f"/attempt/{aid}/q/1"), "option": wrong.id, "go": "check"})
        assert "Неверно" in r.text
        # в режиме обучения ответ нельзя поменять
        s.post(f"/attempt/{aid}/q/1", data={"csrf": csrf(s, f"/attempt/{aid}/q/1"), "option": right.id, "go": "check"})
        db = SessionLocal()
        assert db.get(Attempt, aid).items[0].is_correct is False
        # имитируем истечение времени
        a = db.get(Attempt, aid)
        a.deadline = a.started_at - timedelta(seconds=30)
        db.commit()
        db.close()
        r = s.get(f"/attempt/{aid}/q/2")
        assert "Время вышло" in r.text and "Разбор ответов" in r.text
        # повторная тренировка разрешена (max_attempts=0)
        r = s.post(f"/tests/{tid}/start", data={"csrf": csrf(s, "/home")})
        assert "Вопрос 1 из 3" in r.text


def test_access_control(teacher):
    with TestClient(app) as s:
        login(s, "petrov", "pw1234")
        assert s.get("/admin").url.path == "/home"
        assert s.get("/admin/users").url.path == "/home"
    with TestClient(app) as anon:
        assert anon.get("/home").url.path == "/login"
        r = login(anon, "petrov", "wrong")
        assert "Неверный логин" in r.text


def test_docx_import(teacher):
    from docx import Document
    import io
    d = Document()
    for line in SAMPLE.splitlines()[:11]:
        d.add_paragraph(line)
    buf = io.BytesIO()
    d.save(buf)
    tok = csrf(teacher, "/admin/banks")
    r = teacher.post("/admin/banks", data={"title": "DOCX", "csrf": tok})
    bid = int(r.url.path.rsplit("/", 1)[1])
    r = teacher.post(f"/admin/banks/{bid}/import", data={"csrf": csrf(teacher, f"/admin/banks/{bid}"), "dry_run": "1"},
                     files={"file": ("b.docx", buf.getvalue(), "application/octet-stream")})
    assert "Распознано вопросов: <b>2</b>" in r.text


def test_selected_students_only(teacher):
    """Тест назначен только отмеченным (присутствующим) студентам группы."""
    t = teacher
    tok = csrf(t, "/admin/users")
    r = t.post("/admin/users/import", data={"csrf": tok, "default_group": "A-4",
                                            "lines": "Был Первый;A-4;byl1;pw1111\nНебыл Второй;A-4;nebyl2;pw2222"})
    db = SessionLocal()
    from app.models import User
    byl = db.query(User).filter_by(login="byl1").one()
    bid = db.query(Question).first().bank_id
    db.close()
    # без отмеченных студентов — ошибка
    r = t.post("/admin/tests/new", data={"csrf": csrf(t, "/admin/tests/new"), "title": "Присутствующие",
                                         "bank_id": bid, "access": "students", "num_questions": 2, "is_active": "1"})
    assert "Отметьте хотя бы одного" in r.text
    assert "byl1" not in r.text and "Был Первый" in t.get("/admin/tests/new").text
    r = t.post("/admin/tests/new", data={"csrf": csrf(t, "/admin/tests/new"), "title": "Присутствующие",
                                         "bank_id": bid, "access": "students", "students": [byl.id],
                                         "groups": "A-4", "num_questions": 2, "is_active": "1"})
    assert "отмечено 1 студ." in r.text
    with TestClient(app) as a, TestClient(app) as b:
        login(a, "byl1", "pw1111")
        login(b, "nebyl2", "pw2222")
        assert "Присутствующие" in a.get("/home").text
        assert "Присутствующие" not in b.get("/home").text
        tid = int(re.search(r"Присутствующие.*?/tests/(\d+)/start", a.get("/home").text, re.S).group(1))
        tok_b = re.search(r'name="csrf" value="([^"]+)"', b.get("/password").text).group(1)
        r = b.post(f"/tests/{tid}/start", data={"csrf": tok_b})
        assert "Тест вам не назначен" in r.text
    # опоздавшего добавляем в настройках; переключение на «группу» снимает персональный список
    form = {"csrf": csrf(t, f"/admin/tests/{tid}/edit"), "title": "Присутствующие", "bank_id": bid,
            "access": "groups", "groups": "A-4", "num_questions": 2, "is_active": "1"}
    t.post(f"/admin/tests/{tid}/edit", data=form)
    with TestClient(app) as b:
        login(b, "nebyl2", "pw2222")
        assert "Присутствующие" in b.get("/home").text


def test_grading_scale():
    from app.grading import letter
    assert letter(72)[0] == "C+" and letter(72)[2] == "Хорошо"
    assert letter(40)[0] == "FX" and letter(10)[0] == "F" and letter(100)[0] == "A"


def _proctored_test(t, title, **extra):
    bid = cm_bank_id()
    data = {"csrf": csrf(t, "/admin/tests/new"), "title": title, "bank_id": bid, "num_questions": 3,
            "max_attempts": 0, "is_active": "1", "access": "groups", "groups": "DS-2401"}
    data.update(extra)
    t.post("/admin/tests/new", data=data)
    db = SessionLocal()
    from app.models import Test
    tid = db.query(Test).filter_by(title=title).one().id
    db.close()
    return tid


def _start(s, tid):
    tok = re.search(r'name="csrf" value="([^"]+)"', s.get("/password").text).group(1)
    r = s.post(f"/tests/{tid}/start", data={"csrf": tok})
    return int(re.search(r"/attempt/(\d+)/", str(r.url)).group(1)), tok, r


def test_proctoring_violations_autofinish(teacher):
    t = teacher
    tid = _proctored_test(t, "Контроль-авто", proctor_mode="finish", proctor_limit=2,
                          block_copy="1", single_session="1")
    with TestClient(app) as s:
        login(s, "petrov", "pw1234")
        home = s.get("/home").text
        assert "Ведётся контроль" in home and "после 2 нарушений" in home
        aid, tok, r = _start(s, tid)
        assert 'data-proctor="finish"' in r.text and 'class="nocopy"' in r.text
        ev = lambda **kw: s.post(f"/attempt/{aid}/event", data={"csrf": tok, **kw}).json()
        # короткий возврат без ухода — ничего; копирование — событие без нарушения
        assert ev(kind="copy")["violations"] == 0
        assert ev(kind="copy")["violations"] == 0  # дубль в течение 15 с не пишется
        st = ev(kind="away", pos=1)
        assert st["violations"] == 1 and not st["finished"]
        assert ev(kind="back", duration=12)["violations"] == 1  # возврат не добавляет нарушение
        assert "Нарушений: 1 из 2" in s.get(f"/attempt/{aid}/q/2").text
        st = ev(kind="fullscreen_exit")
        assert st["finished"] is True and st["violations"] == 2
        r = s.get(f"/attempt/{aid}/q/1")
        assert "/result" in str(r.url)
        # после завершения события игнорируются
        assert ev(kind="away")["violations"] == 2
    page = t.get(f"/admin/attempts/{aid}").text
    for label in ("начал тест", "ушёл со страницы теста", "12 с", "вышел из полноэкранного режима",
                  "тест завершён из-за нарушений", "попытка копирования", "нарушений: 2"):
        assert label in page, label
    assert "⚠ 2" in t.get(f"/admin/tests/{tid}/results").text
    from openpyxl import load_workbook
    import io
    ws = load_workbook(io.BytesIO(t.get(f"/admin/tests/{tid}/results.xlsx").content)).active
    assert ws["N4"].value == "Нарушения" and ws["N5"].value == 2


def test_proctoring_closed_page_and_log_mode(teacher):
    t = teacher
    tid = _proctored_test(t, "Контроль-лог", proctor_mode="log")
    with TestClient(app) as s:
        login(s, "petrov", "pw1234")
        aid, tok, r = _start(s, tid)
        s.post(f"/attempt/{aid}/event", data={"csrf": tok, "kind": "unload"})
        # имитируем, что страница была закрыта 40 секунд назад
        db = SessionLocal()
        from app.models import AttemptEvent
        e = db.query(AttemptEvent).filter_by(attempt_id=aid, kind="unload").one()
        e.ts = e.ts - timedelta(seconds=40)
        db.commit()
        db.close()
        st = s.post(f"/attempt/{aid}/event", data={"csrf": tok, "kind": "load"}).json()
        assert st["violations"] == 1 and st["mode"] == "log"
        # в режиме «только фиксировать» студент не видит счётчик
        assert "Нарушений:" not in s.get(f"/attempt/{aid}/q/1").text
    assert "страница теста была закрыта" in t.get(f"/admin/attempts/{aid}").text


def test_single_device(teacher):
    t = teacher
    tid = _proctored_test(t, "Одно-устройство", proctor_mode="warn", single_session="1")
    with TestClient(app) as dev1, TestClient(app) as dev2:
        login(dev1, "petrov", "pw1234")
        aid, tok1, _ = _start(dev1, tid)
        login(dev2, "petrov", "pw1234")
        r = dev2.get(f"/attempt/{aid}/q/1")
        assert r.status_code == 403 and "другом устройстве" in r.text
        tok2 = re.search(r'name="csrf" value="([^"]+)"', dev2.get("/password").text).group(1)
        r = dev2.post(f"/tests/{tid}/start", data={"csrf": tok2})  # «продолжить» с другого устройства
        assert r.status_code == 403 and "другом устройстве" in r.text
        assert dev2.post(f"/attempt/{aid}/event", data={"csrf": tok2, "kind": "away"}).status_code == 403
        assert dev1.get(f"/attempt/{aid}/q/1").status_code == 200
        dash = t.get("/admin").text
        assert "вход с другого устройства" in dash
        t.post(f"/admin/attempts/{aid}/reset-device", data={"csrf": csrf(t, f"/admin/attempts/{aid}")})
        assert dev2.get(f"/attempt/{aid}/q/1").status_code == 200   # новое устройство привязалось
        assert dev1.get(f"/attempt/{aid}/q/1").status_code == 403   # старое теперь не пускает
    assert "преподаватель разрешил другое устройство" in t.get(f"/admin/attempts/{aid}").text


def test_unproctored_ignores_events(teacher):
    t = teacher
    tid = _proctored_test(t, "Без-контроля", proctor_mode="off")
    with TestClient(app) as s:
        login(s, "petrov", "pw1234")
        aid, tok, r = _start(s, tid)
        assert "Ведётся контроль" not in r.text
        assert s.post(f"/attempt/{aid}/event", data={"csrf": tok, "kind": "away"}).json()["violations"] == 0


def test_migration_adds_columns(tmp_path):
    import sqlite3
    from sqlalchemy import create_engine
    from app.migrate import migrate
    db = tmp_path / "old.db"
    c = sqlite3.connect(db)
    c.execute("CREATE TABLE tests (id INTEGER PRIMARY KEY, title VARCHAR)")
    c.execute("CREATE TABLE attempts (id INTEGER PRIMARY KEY)")
    c.execute("INSERT INTO tests (title) VALUES ('старый тест')")
    c.commit(); c.close()
    eng = create_engine(f"sqlite:///{db}")
    added = migrate(eng)
    assert "tests.proctor_mode" in added and "attempts.violations" in added
    assert migrate(eng) == []
    c = sqlite3.connect(db)
    assert c.execute("SELECT title, proctor_mode, proctor_limit FROM tests").fetchone() == ("старый тест", "off", 3)


def test_question_time_sequential(teacher):
    t = teacher
    tid = _proctored_test(t, "Лимит-на-вопрос", question_time=30)
    with TestClient(app) as s:
        login(s, "petrov", "pw1234")
        assert "На каждый вопрос: 30 с" in s.get("/home").text
        aid, tok, r = _start(s, tid)
        assert 'id="qtimer"' in r.text and 'data-sequential="1"' in r.text and "← Назад" not in r.text
        # перейти к вопросу 3 напрямую нельзя — вернёт к текущему
        assert str(s.get(f"/attempt/{aid}/q/3").url).endswith("/q/1")
        db = SessionLocal()
        att = db.get(Attempt, aid)
        it1 = att.items[0]
        right1 = next(o.id for o in it1.question.options if o.is_correct)
        db.close()
        r = s.post(f"/attempt/{aid}/q/1", data={"csrf": tok, "option": right1, "go": "next"})
        assert str(r.url).endswith("/q/2")
        # вернуться к вопросу 1 и переответить нельзя
        assert str(s.get(f"/attempt/{aid}/q/1").url).endswith("/q/2")
        s.post(f"/attempt/{aid}/q/1", data={"csrf": tok, "option": right1, "go": "prev"})
        # время на вопрос 2 истекло (сдвигаем shown_at в прошлое)
        db = SessionLocal()
        att = db.get(Attempt, aid)
        it2 = att.items[1]
        it2.shown_at = it2.shown_at - timedelta(seconds=60)
        right2 = next(o.id for o in it2.question.options if o.is_correct)
        db.commit()
        db.close()
        r = s.post(f"/attempt/{aid}/q/2", data={"csrf": tok, "option": right2, "go": "next"})
        assert str(r.url).endswith("/q/3") and "ответ не засчитан" in r.text
        db = SessionLocal()
        att = db.get(Attempt, aid)
        assert att.items[0].is_correct is True and att.items[1].selected_option_id is None
        assert att.items[1].locked and any(e.kind == "q_timeout" for e in att.events)
        db.close()
        # автопереход по таймеру без ответа на последнем вопросе → подтверждение
        r = s.post(f"/attempt/{aid}/q/3", data={"csrf": tok, "go": "qtimeout"})
        assert "/confirm" in str(r.url) and "Без ответа: 2, 3" in r.text and "Вернуться к вопросу" not in r.text
        r = s.post(f"/attempt/{aid}/finish", data={"csrf": tok})
        assert "1 из 3" in r.text


def test_no_backtrack_without_time(teacher):
    t = teacher
    tid = _proctored_test(t, "Без-возврата", no_backtrack="1")
    with TestClient(app) as s:
        login(s, "petrov", "pw1234")
        aid, tok, r = _start(s, tid)
        assert 'id="qtimer"' not in r.text and "Вернуться к этому вопросу будет нельзя" in r.text
        s.post(f"/attempt/{aid}/q/1", data={"csrf": tok, "go": "next"})  # пропуск без ответа
        r = s.post(f"/attempt/{aid}/q/2", data={"csrf": tok, "go": "finish"})
        assert "Вернуться к вопросу 2" in r.text  # текущий вопрос ещё не закрыт
        assert str(s.get(f"/attempt/{aid}/q/1").url).endswith("/q/2")


def test_seb_required(teacher):
    import hashlib
    t = teacher
    key = "a" * 64
    tid = _proctored_test(t, "Только-SEB", require_seb="1", seb_config_key=key)
    seb_ua = {"user-agent": "Mozilla/5.0 (Windows NT 10.0) Chrome/120 SEB/3.8.0"}
    with TestClient(app) as s:
        login(s, "petrov", "pw1234")
        home = s.get("/home").text
        assert "только в Safe Exam Browser" in home
        tok = re.search(r'name="csrf" value="([^"]+)"', s.get("/password").text).group(1)
        r = s.post(f"/tests/{tid}/start", data={"csrf": tok})
        assert "только в Safe Exam Browser" in r.text and "/attempt/" not in str(r.url)
        # SEB с чужой конфигурацией
        r = s.post(f"/tests/{tid}/start", data={"csrf": tok},
                   headers={**seb_ua, "x-safeexambrowser-configkeyhash": "0" * 64})
        assert "другой конфигурацией" in r.text
        # правильный SEB: хэш = SHA256(URL + Config Key)
        url = f"http://testserver/tests/{tid}/start"
        good = {**seb_ua, "x-safeexambrowser-configkeyhash": hashlib.sha256((url + key).encode()).hexdigest()}
        r = s.post(f"/tests/{tid}/start", data={"csrf": tok}, headers=good, follow_redirects=False)
        assert r.status_code == 303
        aid = int(re.search(r"/attempt/(\d+)/", r.headers["location"]).group(1))
        # фоновые запросы плавной навигации: достаточно User-Agent SEB
        r = s.get(f"/attempt/{aid}/q/1", headers={**seb_ua, "sec-fetch-mode": "cors"})
        assert r.status_code == 200
        # тот же браузер без SEB — отказ и запись в журнал
        r = s.get(f"/attempt/{aid}/q/1")
        assert r.status_code == 403 and "Safe Exam Browser" in r.text
    assert "не через Safe Exam Browser" in t.get(f"/admin/attempts/{aid}").text
    assert "/seb-quit" in TestClient(app).get("/seb-quit").request.url.path
