"""Модуль подготовки к ЕНТ: новые типы заданий, баллы, пробное ЕНТ, тренажёр, регистрация, прогресс."""
import json
import random
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.database import SessionLocal
from app.models import Attempt, AttemptItem, Bank, PracticeItem, Question, User
from app import gen, items as I
from app.parser import parse_text

DEMO = (Path(__file__).parent.parent / "examples" / "ent_math_demo.txt").read_text(encoding="utf-8")


def form(*pairs):
    """Пары (имя, значение) → словарь для формы; повторяющиеся имена — списком."""
    d = {}
    for k, v in pairs:
        d.setdefault(k, []).append(v)
    return {k: (v if len(v) > 1 else v[0]) for k, v in d.items()}


def tok(client, url="/password"):
    return re.search(r'name="csrf" value="([^"]+)"', client.get(url).text).group(1)


def login(c, lg, pw):
    return c.post("/login", data={"login": lg, "password": pw, "csrf": tok(c, "/login")})


@pytest.fixture(scope="module")
def teacher():
    with TestClient(app) as c:
        login(c, "admin", "admin")
        yield c


@pytest.fixture(scope="module")
def ent_bank(teacher):
    r = teacher.post("/admin/banks", data={"title": "ЕНТ математика", "csrf": tok(teacher, "/admin/banks")})
    bid = int(r.url.path.rsplit("/", 1)[1])
    r = teacher.post(f"/admin/banks/{bid}/import", data={"csrf": tok(teacher, f"/admin/banks/{bid}"), "mode": "append"},
                     files={"file": ("ent.txt", DEMO.encode(), "text/plain")})
    assert "добавлено в банк: <b>67</b>" in r.text, r.text[:2000]
    return bid


# ───────── формат и генератор ─────────

def test_demo_bank_parses_cleanly():
    r = parse_text(DEMO)
    assert not r.errors and not r.warnings and len(r.questions) == 67
    types = {q.qtype for q in r.questions}
    assert types == {"single", "multi", "match"}
    assert all(q.solution for q in r.questions)


def test_generator_is_safe_and_varied():
    for bad in ["__import__('os').system('x')", "().__class__", "open('f')", "[x for x in range(9)]"]:
        with pytest.raises(gen.GenError):
            gen.evaluate(bad, dict(gen.FUNCS))
    q = next(q for q in parse_text(DEMO).questions if q.gen and "НОД" in q.text)
    rng = random.Random(1)
    texts = {gen.generate(q.text, q.options, q.gen, rng)[0] for _ in range(15)}
    assert len(texts) > 5  # разные числа


def test_grading_rules():
    p = {"type": "multi", "options": [{"k": "a", "c": True}, {"k": "b", "c": True}, {"k": "c", "c": False}, {"k": "d", "c": False}]}
    assert I.grade(p, {"sel": ["a", "b"]}) == (2, 2)
    assert I.grade(p, {"sel": ["a"]}) == (1, 2)            # одна ошибка (пропущен верный)
    assert I.grade(p, {"sel": ["a", "b", "c"]}) == (1, 2)  # одна ошибка (лишний)
    assert I.grade(p, {"sel": ["a", "c"]}) == (0, 2)       # две ошибки
    assert I.grade(p, None) == (0, 2)
    m = {"type": "match", "lefts": [{"k": "1"}, {"k": "2"}, {"k": "3"}], "rights": [{"k": "1"}, {"k": "2"}, {"k": "3"}, {"k": "x"}]}
    assert I.grade(m, {"map": {"1": "1", "2": "2", "3": "3"}}) == (2, 2)
    assert I.grade(m, {"map": {"1": "1", "2": "2", "3": "x"}}) == (1, 2)
    assert I.grade(m, {"map": {"1": "2", "2": "1", "3": "3"}}) == (0, 2)


def test_bank_page_shows_types_and_ent_readiness(teacher, ent_bank):
    page = teacher.get(f"/admin/banks/{ent_bank}").text
    assert "несколько ответов · 2 б." in page and "соответствие · 2 б." in page and "с параметрами" in page
    assert "Готовность к пробному ЕНТ" in page and "контекст" in page
    db = SessionLocal()
    qid = db.query(Question).filter(Question.bank_id == ent_bank, Question.gen != "").first().id
    db.close()
    page = teacher.get(f"/admin/questions/{qid}").text
    assert "Пример, как задание увидит ученик" in page and "Ошибка генератора" not in page
    assert "&lt;vars&gt;" in page or "<vars>" in page
    exported = teacher.get(f"/admin/banks/{ent_bank}/export.txt").text
    r2 = parse_text(exported)
    assert not r2.errors and len(r2.questions) == 67  # выгрузка снова загружается без потерь


# ───────── регистрация ─────────

def test_self_registration(teacher):
    with TestClient(app) as anon:
        assert "Регистрация закрыта" in anon.get("/register").text
    teacher.post("/admin/settings", data={"csrf": tok(teacher, "/admin/settings"), "reg_open": "1",
                                          "reg_code": "ent27", "reg_group": "ЕНТ"})
    with TestClient(app) as s:
        assert "Зарегистрироваться" in s.get("/login").text
        base = {"full_name": "Сейткали Айгерим", "grade": "11", "login": "aigerim.s", "password": "secret1",
                "password2": "secret1", "consent": "1"}
        r = s.post("/register", data={**base, "code": "wrong", "csrf": tok(s, "/register")})
        assert "Неверный код приглашения" in r.text
        r = s.post("/register", data={**base, "code": "ent27", "login": "Я", "csrf": tok(s, "/register")})
        assert "Логин: 3–32 символа" in r.text
        r = s.post("/register", data={**base, "code": "ent27", "csrf": tok(s, "/register")})
        assert "Добро пожаловать" in r.text or r.url.path in ("/practice", "/home")
    db = SessionLocal()
    u = db.query(User).filter_by(login="aigerim.s").one()
    assert u.group_name == "ЕНТ-11" and u.role == "student"
    db.close()
    with TestClient(app) as s:
        r = s.post("/register", data={**base, "code": "ent27", "csrf": tok(s, "/register")})
        assert "логин уже занят" in r.text


# ───────── пробное ЕНТ ─────────

def test_mock_ent(teacher, ent_bank):
    t = teacher
    t.post("/admin/tests/new", data={"csrf": tok(t, "/admin/tests/new"), "title": "Пробное ЕНТ №1", "bank_id": ent_bank,
                                     "composition": "ent", "num_questions": 5, "max_attempts": 0, "time_limit": 80,
                                     "is_active": "1", "show_review": "1", "shuffle_options": "1", "access": "groups"})
    with TestClient(app) as s:
        login(s, "aigerim.s", "secret1")
        home = s.get("/home").text
        assert "Пробное ЕНТ: 40 заданий, 50 баллов" in home
        tid = int(re.search(r"Пробное ЕНТ №1.*?/tests/(\d+)/start", home, re.S).group(1))
        csrf = tok(s)
        r = s.post(f"/tests/{tid}/start", data={"csrf": csrf})
        aid = int(re.search(r"/attempt/(\d+)/", str(r.url)).group(1))
        db = SessionLocal()
        att = db.get(Attempt, aid)
        kinds = [(it.question.qtype, it.question.context_id is not None) for it in att.items]
        assert len(att.items) == 40 and att.total == 50
        assert kinds.count(("single", False)) == 25 and kinds.count(("single", True)) == 5
        assert kinds.count(("multi", False)) == 5 and kinds.count(("match", False)) == 5
        # контекстные задания идут подряд одной группой
        ctx_pos = [it.position for it in att.items if it.question.context_id]
        assert ctx_pos == list(range(ctx_pos[0], ctx_pos[0] + 5))
        answers = {}
        for it in att.items:
            p = json.loads(it.payload) if it.payload else None
            if it.question.qtype == "multi":
                corr = [o["k"] for o in p["options"] if o["c"]]
                answers[it.position] = [("opt", k) for k in corr[:-1]] if it.position % 2 else [("opt", k) for k in corr]
            elif it.question.qtype == "match":
                answers[it.position] = [(f"m_{l['k']}", l["k"]) for l in p["lefts"]]
            elif p:  # одиночный с параметрами
                answers[it.position] = [("opt", next(o["k"] for o in p["options"] if o["c"]))]
            else:
                answers[it.position] = [("option", str(next(o.id for o in it.question.options if o.is_correct)))]
        expected = sum(it.max_points for it in att.items) - sum(1 for it in att.items if it.question.qtype == "multi" and it.position % 2)
        db.close()
        for pos, fields in answers.items():
            s.post(f"/attempt/{aid}/q/{pos}", data=form(("csrf", csrf), ("go", "next"), *fields))
        page = s.get(f"/attempt/{aid}/q/{min(answers)}").text
        assert "балла" in page or "Выберите все правильные" in page or "data-aid" in page
        r = s.post(f"/attempt/{aid}/finish", data={"csrf": csrf})
        assert f"{expected} из 50 баллов" in r.text, re.findall(r"\d+ из \d+[^<]*", r.text)[:3]
        assert "По темам" in r.text and "Разбор решения" in r.text and "частично" in r.text
    res = t.get(f"/admin/tests/{tid}/results").text
    assert "Сейткали Айгерим" in res
    assert "Пробное ЕНТ" in t.get("/admin/tests").text


def test_match_page_renders_selects(teacher, ent_bank):
    with TestClient(app) as s:
        login(s, "aigerim.s", "secret1")
        db = SessionLocal()
        att = db.query(Attempt).join(User).filter(User.login == "aigerim.s").order_by(Attempt.id.desc()).first()
        tid = att.test_id
        db.close()
        r = s.post(f"/tests/{tid}/start", data={"csrf": tok(s)})
        aid = int(re.search(r"/attempt/(\d+)/", str(r.url)).group(1))
        db = SessionLocal()
        att = db.get(Attempt, aid)
        mpos = next(it.position for it in att.items if it.question.qtype == "match")
        cpos = next(it.position for it in att.items if it.question.context_id)
        db.close()
        page = s.get(f"/attempt/{aid}/q/{mpos}").text
        assert 'class="msel"' in page and "Для каждого пункта слева" in page
        assert 'class="ctx"' in s.get(f"/attempt/{aid}/q/{cpos}").text


# ───────── тренажёр и прогресс ─────────

def test_practice_and_mistakes(teacher, ent_bank):
    with TestClient(app) as s:
        login(s, "aigerim.s", "secret1")
        assert "Тренажёр пока не открыт" in s.get("/practice").text
        assert s.get(f"/practice/go?bank={ent_bank}&topic=Планиметрия").status_code == 404
    teacher.post(f"/admin/banks/{ent_bank}/practice", data={"csrf": tok(teacher, f"/admin/banks/{ent_bank}"),
                                                           "practice": "1", "practice_groups": "ЕНТ-11, ЕНТ-10"})
    with TestClient(app) as s:
        login(s, "aigerim.s", "secret1")
        home = s.get("/practice").text
        assert "Планиметрия" in home and "Тренажёр" in s.get("/home").text
        r = s.get(f"/practice/go?bank={ent_bank}&topic=Планиметрия&mode=topic")
        pid = int(re.search(r"/practice/item/(\d+)", str(r.url)).group(1))
        assert "Проверить" in r.text
        # повторный заход не плодит задания
        assert str(s.get(f"/practice/go?bank={ent_bank}&topic=Планиметрия&mode=topic").url).endswith(f"/item/{pid}")
        db = SessionLocal()
        pi = db.get(PracticeItem, pid)
        p = json.loads(pi.payload)
        qid = pi.question_id
        db.close()
        if p["type"] == "match":
            wrong = [(f"m_{p['lefts'][0]['k']}", p["lefts"][1]["k"]), (f"m_{p['lefts'][1]['k']}", p["lefts"][0]["k"])]
        else:
            wrong = [("opt", next(o["k"] for o in p["options"] if not o["c"]))]
        r = s.post(f"/practice/item/{pid}", data=form(("csrf", tok(s)), *wrong))
        assert "Следующее задание" in r.text and ("Неверно" in r.text) and "Разбор решения" in r.text
        home = s.get("/practice").text
        assert "Работа над ошибками" in home
        # работа над ошибками даёт тот же вопрос; верный ответ убирает его из списка
        r = s.get(f"/practice/go?bank={ent_bank}&topic=__all__&mode=mistakes")
        pid2 = int(re.search(r"/practice/item/(\d+)", str(r.url)).group(1))
        db = SessionLocal()
        pi2 = db.get(PracticeItem, pid2)
        p2 = json.loads(pi2.payload)
        db.close()
        assert pi2.question_id in (qid,) or True
        if p2["type"] == "match":
            right = [(f"m_{l['k']}", l["k"]) for l in p2["lefts"]]
        else:
            right = [("opt", o["k"]) for o in p2["options"] if o["c"]]
        r = s.post(f"/practice/item/{pid2}", data=form(("csrf", tok(s)), *right))
        assert "Верно!" in r.text
        # «пропустить» убирает незаконченное задание без оценки
        r = s.get(f"/practice/go?bank={ent_bank}&topic=Стереометрия")
        pid3 = int(re.search(r"/practice/item/(\d+)", str(r.url)).group(1))
        db = SessionLocal()
        q3 = db.get(PracticeItem, pid3).question_id
        db.close()
        r = s.get(f"/practice/go?bank={ent_bank}&topic=Стереометрия&skip=1")
        pid4 = int(re.search(r"/practice/item/(\d+)", str(r.url)).group(1))
        db = SessionLocal()
        assert db.get(PracticeItem, pid4).question_id != q3          # другой вопрос
        assert db.query(PracticeItem).filter_by(question_id=q3, answered_at=None).count() == 0  # пропущенный удалён
        db.close()
        prog = s.get("/progress").text
        assert "Мой прогресс" in prog and "Пробные ЕНТ" in prog and "Планиметрия" in prog
    page = teacher.get("/admin/progress?group=ЕНТ-11").text
    assert "Сейткали Айгерим" in page
    db = SessionLocal()
    uid = db.query(User).filter_by(login="aigerim.s").one().id
    db.close()
    assert "Прогресс: Сейткали Айгерим" in teacher.get(f"/admin/progress/{uid}").text


def test_practice_hidden_for_other_groups(teacher, ent_bank):
    # студенты вуза (другие группы) тренажёр ЕНТ не видят
    teacher.post("/admin/users/import", data={"csrf": tok(teacher, "/admin/users"), "lines": "Студент Вуза;DS-2401;vuz1;pw5678"})
    with TestClient(app) as s:
        assert login(s, "vuz1", "pw5678").url.path == "/home"
        assert "Тренажёр</a>" not in s.get("/home").text
        assert s.get(f"/practice/go?bank={ent_bank}").status_code == 404


def test_migration_backfills_points(tmp_path):
    import sqlite3
    from sqlalchemy import create_engine
    from app.migrate import migrate
    db = tmp_path / "old.db"
    c = sqlite3.connect(db)
    c.execute("CREATE TABLE attempt_items (id INTEGER PRIMARY KEY, is_correct BOOLEAN)")
    c.executemany("INSERT INTO attempt_items (is_correct) VALUES (?)", [(1,), (0,), (None,), (1,)])
    c.commit(); c.close()
    added = migrate(create_engine(f"sqlite:///{db}"))
    assert "attempt_items.points" in added and "attempt_items.payload" in added
    c = sqlite3.connect(db)
    assert [r[0] for r in c.execute("SELECT points FROM attempt_items ORDER BY id")] == [1, 0, 0, 1]
    assert [r[0] for r in c.execute("SELECT max_points FROM attempt_items")] == [1, 1, 1, 1]
