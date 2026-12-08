"""ИИ-помощник: настройки, вопросы по заданию (с подсказками без ответа), генерация заданий, ограничения.
Настоящий DeepSeek не вызывается — запросы подменяются заглушкой."""
import json
import re

import httpx
import pytest
from fastapi.testclient import TestClient

from app import ai
from app.database import SessionLocal
from app.main import app
from app.models import Attempt, PracticeItem

GENERATED = """Вот задания:
```
<question>Решите уравнение $2x + 3 = 7$.
<variant>2
<variant>5
<variant>-2
<variant>4
<solution>$2x = 4$, $x = 2$.

<multi>Какие числа являются корнями уравнения $x^2 = 4$?
<variant+>2
<variant+>-2
<variant>4
<variant>0
<variant>1
<solution>$x = \\pm 2$.
```
Удачи!"""

CALLS = []
REAL_REQUEST = ai._request  # настоящая функция — для проверки сообщений об ошибках


def fake_request(cfg, method, path, payload, timeout):
    CALLS.append({"path": path, "payload": payload, "key": cfg["key"], "model": cfg["model"]})
    if path == "/models":
        return {"data": [{"id": "deepseek-flash"}, {"id": "deepseek-v4-pro"}]}
    system = payload["messages"][0]["content"]
    text = GENERATED if "методист" in system else "Подумайте, какую формулу применить: $a^2$."
    return {"choices": [{"message": {"content": text}}]}


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    monkeypatch.setattr(ai, "_request", fake_request)
    CALLS.clear()


def tok(client, url="/password"):
    return re.search(r'name="csrf" value="([^"]+)"', client.get(url).text).group(1)


def login(c, lg, pw):
    return c.post("/login", data={"login": lg, "password": pw, "csrf": tok(c, "/login")})


def ask(c, kind, oid, q="Как решать?"):
    return c.post("/ai/ask", data={"csrf": tok(c), "kind": kind, "oid": oid, "q": q, "history": "[]"})


def settings(t, **kw):
    data = {"csrf": tok(t, "/admin/settings"), "ai_students": "1", "ai_hints": "1", "ai_daily_limit": "20"}
    data.update(kw)
    return t.post("/admin/settings/ai", data={k: v for k, v in data.items() if v is not None})


@pytest.fixture(scope="module")
def env():
    with TestClient(app) as t:
        login(t, "admin", "admin")
        r = t.post("/admin/banks", data={"title": "ИИ банк", "csrf": tok(t, "/admin/banks")})
        bid = int(r.url.path.rsplit("/", 1)[1])
        src = "<topic>Уравнения\n<question>Решите $x + 1 = 3$.\n<variant>2\n<variant>3\n<variant>4\n<solution>$x = 2$.\n"
        t.post(f"/admin/banks/{bid}/import", data={"csrf": tok(t, f"/admin/banks/{bid}"), "mode": "append", "text": src})
        t.post(f"/admin/banks/{bid}/practice", data={"csrf": tok(t, f"/admin/banks/{bid}"), "practice": "1",
                                                     "practice_groups": "AI-1"})
        t.post("/admin/users/import", data={"csrf": tok(t, "/admin/users"), "default_group": "AI-1",
                                            "lines": "Ии Ученик;AI-1;ai.stud;pw12345\nИи Второй;AI-1;ai.two;pw12345"})
        yield t, bid


def practice_item(s, bid):
    r = s.get(f"/practice/go?bank={bid}&topic=Уравнения&mode=topic")
    return int(r.url.path.rsplit("/", 1)[1]), r.text


def test_clean_generated():
    out = ai.clean_generated(GENERATED)
    assert out.startswith("<question>") and "```" not in out and "Вот задания" not in out


def test_http_errors_are_explained(monkeypatch):
    cfg = {"key": "sk-test", "model": "m", "base_url": "https://example.invalid"}
    for code, words in [(401, "ключ"), (402, "средства"), (429, "Подождите"), (503, "недоступен")]:
        monkeypatch.setattr(httpx, "request", lambda *a, _c=code, **k: httpx.Response(_c, json={"error": {"message": "x"}}))
        with pytest.raises(ai.AIError, match=words):
            REAL_REQUEST(cfg, "POST", "/chat/completions", {}, 5)

    def boom(*a, **k):
        raise httpx.ConnectError("no route")
    monkeypatch.setattr(httpx, "request", boom)
    with pytest.raises(ai.AIError, match="интернет"):
        REAL_REQUEST(cfg, "GET", "/models", None, 5)




def test_not_configured(env):
    t, bid = env
    with TestClient(app) as s:
        login(s, "ai.stud", "pw12345")
        pid, html = practice_item(s, bid)
        assert "ai-chat" not in html  # ключа нет — кнопки нет
        r = ask(s, "practice", pid)
        assert r.status_code == 400 and "выключен" in r.json()["error"]
    assert not CALLS


def test_settings_key_masked(env):
    t, bid = env
    settings(t, ai_key="sk-secret-1234567890abcd", ai_model="", action="save")
    html = t.get("/admin/settings").text
    assert "sk-secret-1234567890abcd" not in html and "abcd" in html
    r = settings(t, action="test")
    assert "Подключение работает" in r.text and "deepseek-v4-pro" in r.text
    assert CALLS[-1]["key"] == "sk-secret-1234567890abcd" and CALLS[-1]["model"] == ai.DEFAULT_MODEL


def test_hint_before_answer_hides_key(env):
    t, bid = env
    settings(t, action="save")
    with TestClient(app) as s:
        login(s, "ai.stud", "pw12345")
        pid, html = practice_item(s, bid)
        assert "ai-chat" in html and "Подсказка от ИИ" in html
        r = ask(s, "practice", pid, "Какой ответ?")
        assert r.status_code == 200 and r.json()["hint_mode"] is True and "$a^2$" in r.json()["answer"]
        sent = json.dumps(CALLS[-1]["payload"], ensure_ascii=False)
        assert "ключ)" not in sent and "Не называй правильный ответ" in sent and "Ии Ученик" not in sent
        # отвечаем — теперь ИИ получает ключ и ответ ученика
        db = SessionLocal()
        pi = db.get(PracticeItem, pid)
        wrong = next(o["k"] for o in json.loads(pi.payload)["options"] if not o["c"])
        db.close()
        s.post(f"/practice/item/{pid}", data={"csrf": tok(s), "opt": wrong})
        r = ask(s, "practice", pid, "Где ошибка?")
        assert r.json()["hint_mode"] is False
        sent = json.dumps(CALLS[-1]["payload"], ensure_ascii=False)
        assert "Правильный ответ (ключ)" in sent and "Ответ ученика" in sent

        # чужое задание недоступно
    with TestClient(app) as s2:
        login(s2, "ai.two", "pw12345")
        assert ask(s2, "practice", pid).status_code == 404
        assert ask(s2, "question", 1).status_code == 404  # редактор вопросов — только преподавателю


def test_hints_off(env):
    t, bid = env
    settings(t, ai_hints=None, action="save")
    with TestClient(app) as s:
        login(s, "ai.two", "pw12345")
        pid, html = practice_item(s, bid)
        assert "после ответа" in ask(s, "practice", pid).json()["error"]
    settings(t, action="save")


def test_daily_limit(env):
    t, bid = env
    settings(t, ai_daily_limit="2", action="save")
    with TestClient(app) as s:
        login(s, "ai.two", "pw12345")
        pid, _ = practice_item(s, bid)
        assert ask(s, "practice", pid).status_code == 200
        assert ask(s, "practice", pid).status_code == 200
        r = ask(s, "practice", pid)
        assert r.status_code == 400 and "Лимит" in r.json()["error"]
    settings(t, action="save")


def test_blocked_during_test_and_review_after(env):
    t, bid = env
    t.post("/admin/tests/new", data={"csrf": tok(t, "/admin/tests/new"), "title": "ИИ-тест", "bank_id": bid,
                                     "mode": "exam", "num_questions": 1, "time_limit": 10, "max_attempts": 0,
                                     "groups": "AI-1", "is_active": "1", "show_review": "1", "topic": ""})
    with TestClient(app) as s:
        login(s, "ai.stud", "pw12345")
        pid, _ = practice_item(s, bid)
        home = s.get("/home").text
        tid = int(re.search(r"ИИ-тест.*?/tests/(\d+)/start", home, re.S).group(1))
        r = s.post(f"/tests/{tid}/start", data={"csrf": tok(s, "/home")})
        aid = int(re.search(r"/attempt/(\d+)/", str(r.url)).group(1))
        assert "ai-chat" not in r.text
        r = ask(s, "practice", pid)
        assert r.status_code == 400 and "Во время теста" in r.json()["error"]
        db = SessionLocal()
        item_id = db.get(Attempt, aid).items[0].id
        db.close()
        r = ask(s, "attempt", item_id)  # сам текущий тест — тоже нельзя
        assert r.status_code == 400 and "Во время теста" in r.json()["error"]
        s.post(f"/attempt/{aid}/finish", data={"csrf": tok(s, f"/attempt/{aid}/confirm")})
        res = s.get(f"/attempt/{aid}/result").text
        assert "ai-chat" in res and "Спросить ИИ об этом задании" in res
        assert ask(s, "attempt", item_id).status_code == 200
        assert "Правильный ответ (ключ)" in json.dumps(CALLS[-1]["payload"], ensure_ascii=False)


def test_teacher_question_and_generation(env):
    t, bid = env
    page = t.get(f"/admin/banks/{bid}").text
    assert f"/admin/banks/{bid}/ai" in page
    qid = int(re.search(r"/admin/questions/(\d+)", page).group(1))
    assert "Проверить ключ" in t.get(f"/admin/questions/{qid}").text
    assert ask(t, "question", qid, "Проверь ключ").status_code == 200

    r = t.post(f"/admin/banks/{bid}/ai", data={"csrf": tok(t, f"/admin/banks/{bid}/ai"), "topic": "Уравнения",
                                               "level": "hard", "count": 2, "kind": "mix", "lang": "ru", "notes": ""})
    assert "Результат: 2 заданий" in r.text and "&lt;topic&gt;Уравнения" in r.text
    sent = json.dumps(CALLS[-1]["payload"], ensure_ascii=False)
    assert "сложный" in sent and "Решите $x + 1 = 3$" in sent  # пример и «не повторять» из банка
    text = re.search(r'<textarea name="text"[^>]*>(.*?)</textarea>', r.text, re.S).group(1)
    import html as H
    r = t.post(f"/admin/banks/{bid}/import", data={"csrf": tok(t, f"/admin/banks/{bid}"), "mode": "append",
                                                   "text": H.unescape(text)})
    assert "добавлено в банк: <b>2</b>" in r.text
