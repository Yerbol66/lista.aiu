"""Задачи с параметрами: безопасное вычисление переменных и подстановка в текст.

Формат в банке вопросов:

    <question>Найдите расстояние между точками A({x1}; {y1}) и B({x1+a}; {y1+b}).
    <vars>x1 = randint(-6, 6); y1 = randint(-6, 6)
    k = choice([(3, 4), (6, 8), (5, 12)]); a = k[0]*choice([-1, 1]); b = k[1]*choice([-1, 1])
    <variant>{sq(a*a + b*b)}
    <variant>{abs(a) + abs(b)}
    <variant>{a*a + b*b}

В фигурных скобках — выражение. Разрешены только арифметика, сравнения, условное выражение
и функции из списка FUNCS; никакой код, кроме этого, выполнить нельзя.
"""
from __future__ import annotations

import ast
import math
import random
import re
from fractions import Fraction

MAX_POW = 10_000
MAX_NUM = 10 ** 15


class GenError(Exception):
    pass


def _clip(x):
    if isinstance(x, (int, float)) and not isinstance(x, bool) and abs(x) > MAX_NUM:
        raise GenError("слишком большое число")
    return x


# ── функции, доступные в генераторах ──

def _sq(n) -> str:
    """√n в упрощённом виде: sq(20) -> '2√5', sq(16) -> '4'."""
    n = int(n)
    if n < 0:
        raise GenError("sq(): отрицательное число")
    k, m = 1, n
    d = 2
    while d * d <= m:
        while m % (d * d) == 0:
            k *= d
            m //= d * d
        d += 1
    if m == 1:
        return str(k)
    return f"√{m}" if k == 1 else f"{k}√{m}"


def _fr(p, q=1) -> str:
    """Несократимая дробь: fr(6, 8) -> '3/4', fr(4, 2) -> '2'."""
    f = Fraction(p) / Fraction(q)
    return fmt(f)


FUNCS = {
    "randint": None, "choice": None, "sample": None, "shuffle_list": None,  # подставляются с rng
    "abs": abs, "round": round, "min": min, "max": max, "int": int, "float": float,
    "sqrt": math.sqrt, "isqrt": math.isqrt, "gcd": math.gcd, "lcm": math.lcm,
    "sin": math.sin, "cos": math.cos, "tan": math.tan, "log": math.log, "exp": math.exp,
    "floor": math.floor, "ceil": math.ceil, "factorial": lambda n: math.factorial(min(int(n), 20)),
    "comb": math.comb, "perm": math.perm, "pi": math.pi,
    "Fraction": Fraction, "frac": Fraction, "sq": _sq, "fr": _fr, "str": str, "len": len,
    "sum": sum, "range": lambda *a: list(range(*a))[:1000], "sorted": sorted,
}

_BIN = {ast.Add: lambda a, b: a + b, ast.Sub: lambda a, b: a - b, ast.Mult: lambda a, b: a * b,
        ast.Div: lambda a, b: (Fraction(a) / Fraction(b) if isinstance(a, (int, Fraction)) and isinstance(b, (int, Fraction)) else a / b),
        ast.FloorDiv: lambda a, b: a // b, ast.Mod: lambda a, b: a % b}
_CMP = {ast.Eq: lambda a, b: a == b, ast.NotEq: lambda a, b: a != b, ast.Lt: lambda a, b: a < b,
        ast.LtE: lambda a, b: a <= b, ast.Gt: lambda a, b: a > b, ast.GtE: lambda a, b: a >= b,
        ast.In: lambda a, b: a in b, ast.NotIn: lambda a, b: a not in b}


def _eval(node, env):
    if isinstance(node, ast.Expression):
        return _eval(node.body, env)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float, str, bool)):
        return node.value
    if isinstance(node, ast.Name):
        if node.id in env:
            return env[node.id]
        raise GenError(f"неизвестное имя «{node.id}»")
    if isinstance(node, ast.BinOp):
        a, b = _eval(node.left, env), _eval(node.right, env)
        if isinstance(node.op, ast.Pow):
            if isinstance(b, (int, float, Fraction)) and abs(b) > 64 or abs(a) > MAX_POW and b > 2:
                raise GenError("слишком большая степень")
            r = a ** b
        elif type(node.op) in _BIN:
            if isinstance(node.op, (ast.Div, ast.FloorDiv, ast.Mod)) and b == 0:
                raise GenError("деление на ноль")
            r = _BIN[type(node.op)](a, b)
        else:
            raise GenError("недопустимая операция")
        return _clip(r)
    if isinstance(node, ast.UnaryOp):
        v = _eval(node.operand, env)
        if isinstance(node.op, ast.USub):
            return -v
        if isinstance(node.op, ast.UAdd):
            return +v
        if isinstance(node.op, ast.Not):
            return not v
        raise GenError("недопустимая операция")
    if isinstance(node, ast.BoolOp):
        vals = [_eval(v, env) for v in node.values]
        return all(vals) if isinstance(node.op, ast.And) else any(vals)
    if isinstance(node, ast.Compare):
        left = _eval(node.left, env)
        for op, comp in zip(node.ops, node.comparators):
            right = _eval(comp, env)
            if type(op) not in _CMP or not _CMP[type(op)](left, right):
                return False
            left = right
        return True
    if isinstance(node, ast.IfExp):
        return _eval(node.body, env) if _eval(node.test, env) else _eval(node.orelse, env)
    if isinstance(node, (ast.Tuple, ast.List)):
        return [_eval(e, env) for e in node.elts] if isinstance(node, ast.List) else tuple(_eval(e, env) for e in node.elts)
    if isinstance(node, ast.Subscript):
        return _eval(node.value, env)[_eval(node.slice, env)]
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and not node.keywords:
        fn = env.get(node.func.id)
        if fn is None or node.func.id not in FUNCS:
            raise GenError(f"функция «{node.func.id}» не разрешена")
        return _clip(fn(*[_eval(a, env) for a in node.args]))
    raise GenError(f"недопустимая конструкция: {type(node).__name__}")


def evaluate(expr: str, env: dict):
    try:
        tree = ast.parse(expr.strip(), mode="eval")
    except SyntaxError as e:
        raise GenError(f"ошибка в выражении «{expr.strip()}»: {e.msg}")
    return _eval(tree, env)


def _base_env(rng: random.Random) -> dict:
    env = dict(FUNCS)
    env["randint"] = lambda a, b: rng.randint(int(a), int(b))
    env["choice"] = lambda seq: rng.choice(list(seq))
    env["sample"] = lambda seq, k: rng.sample(list(seq), int(k))
    env["shuffle_list"] = lambda seq: rng.sample(list(seq), len(seq))
    return env


_ASSIGN = re.compile(r"^\s*([A-Za-z_]\w*)\s*=(?!=)\s*(.+)$")


def run_vars(code: str, rng: random.Random) -> dict:
    """Выполняет присваивания «имя = выражение» (через ; или с новой строки).
    Строка «require условие» — повторить генерацию, если условие ложно."""
    env = _base_env(rng)
    for raw in re.split(r"[;\n]", code):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("require "):
            if not evaluate(line[len("require "):], env):
                raise _Retry()
            continue
        m = _ASSIGN.match(line)
        if not m:
            raise GenError(f"ожидалось «имя = выражение», получено «{line}»")
        if m.group(1) in FUNCS:
            raise GenError(f"имя «{m.group(1)}» зарезервировано")
        env[m.group(1)] = evaluate(m.group(2), env)
    return env


class _Retry(Exception):
    pass


def fmt(v) -> str:
    """Человеческая запись числа: 3.0 -> 3, Fraction(3,4) -> 3/4, -2 -> −2."""
    if isinstance(v, bool):
        s = "да" if v else "нет"
    elif isinstance(v, Fraction):
        s = str(v.numerator) if v.denominator == 1 else f"{v.numerator}/{v.denominator}"
    elif isinstance(v, float):
        if v.is_integer():
            s = str(int(v))
        else:
            s = f"{v:.4f}".rstrip("0").rstrip(".")
    elif isinstance(v, (list, tuple)):
        s = "; ".join(fmt(x) for x in v)
    else:
        s = str(v)
    return s.replace("-", "−") if re.match(r"^-\d|^-\d", s) or re.search(r"(?<![\w])-\d", s) else s


def fill(template: str, env: dict) -> str:
    """Подставляет {выражение} в текст. {{ и }} — буквальные фигурные скобки (для LaTeX):
    например, 2^{{{n}}} даёт 2^{5}. Разбор слева направо, как в str.format."""
    out, i, n = [], 0, len(template)
    while i < n:
        ch = template[i]
        if ch == "{":
            if template.startswith("{{", i):
                out.append("{"); i += 2; continue
            j = template.find("}", i + 1)
            if j == -1:
                raise GenError("незакрытая фигурная скобка {")
            out.append(fmt(evaluate(template[i + 1:j], env)))
            i = j + 1
        elif ch == "}":
            out.append("}"); i += 2 if template.startswith("}}", i) else 1
        else:
            out.append(ch); i += 1
    return "".join(out)


def generate(text: str, options: list[str], code: str, rng: random.Random, tries: int = 40,
             extra: list[str] | tuple = ()):
    """Возвращает (текст, [варианты]) с подставленными значениями (и [доп. тексты], если передан extra —
    например, разбор решения). Перегенерирует, пока все варианты не станут различными."""
    last_err = None
    for _ in range(tries):
        try:
            env = run_vars(code, rng)
            t = fill(text, env)
            opts = [fill(o, env) for o in options]
            ext = [fill(x, env) for x in extra]
        except _Retry:
            continue
        except (GenError, ArithmeticError, ValueError, TypeError, IndexError, KeyError) as e:
            last_err = e
            raise GenError(str(e)) from e
        if len({o.strip() for o in opts}) == len(opts):
            return (t, opts, ext) if extra else (t, opts)
    if last_err:
        raise GenError(str(last_err))
    raise GenError("не удалось получить различные варианты ответа — проверьте неправильные варианты или условия require")


def check(text: str, options: list[str], code: str, runs: int = 25) -> str | None:
    """Проверка генератора при загрузке банка: None — всё в порядке, иначе текст ошибки."""
    rng = random.Random(12345)
    try:
        for _ in range(runs):
            generate(text, options, code, rng)
    except GenError as e:
        return str(e)
    return None
