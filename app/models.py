from datetime import datetime

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Integer, String, Table, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .database import Base

# Студенты, которым персонально назначен тест (например, присутствующие в аудитории)
test_students = Table(
    "test_students", Base.metadata,
    Column("test_id", ForeignKey("tests.id", ondelete="CASCADE"), primary_key=True),
    Column("user_id", ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
)


def now() -> datetime:
    return datetime.now().replace(microsecond=0)


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    login: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    full_name: Mapped[str] = mapped_column(String(200), default="")
    group_name: Mapped[str] = mapped_column(String(64), default="", index=True)
    password_hash: Mapped[str] = mapped_column(String(256))
    role: Mapped[str] = mapped_column(String(16), default="student")  # teacher | student
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)

    attempts: Mapped[list["Attempt"]] = relationship(back_populates="user", cascade="all, delete-orphan")

    @property
    def is_teacher(self) -> bool:
        return self.role == "teacher"


class Bank(Base):
    """Банк вопросов (обычно — по одной дисциплине)."""
    __tablename__ = "banks"
    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    practice: Mapped[bool] = mapped_column(Boolean, default=False)  # открыт в тренажёре
    practice_groups: Mapped[str] = mapped_column(String(500), default="")  # пусто = всем

    questions: Mapped[list["Question"]] = relationship(
        back_populates="bank", cascade="all, delete-orphan", order_by="Question.order_no"
    )
    tests: Mapped[list["Test"]] = relationship(back_populates="bank", cascade="all, delete-orphan")

    @property
    def practice_group_list(self) -> list[str]:
        return [g.strip() for g in self.practice_groups.split(",") if g.strip()]


class Context(Base):
    """Общий текст (условие, таблица) для группы контекстных заданий."""
    __tablename__ = "contexts"
    id: Mapped[int] = mapped_column(primary_key=True)
    bank_id: Mapped[int] = mapped_column(ForeignKey("banks.id", ondelete="CASCADE"), index=True)
    text: Mapped[str] = mapped_column(Text)


class Question(Base):
    __tablename__ = "questions"
    id: Mapped[int] = mapped_column(primary_key=True)
    bank_id: Mapped[int] = mapped_column(ForeignKey("banks.id", ondelete="CASCADE"), index=True)
    order_no: Mapped[int] = mapped_column(Integer, default=0)
    topic: Mapped[str] = mapped_column(String(200), default="")
    text: Mapped[str] = mapped_column(Text)
    qtype: Mapped[str] = mapped_column(String(16), default="single")  # single | multi | match
    context_id: Mapped[int | None] = mapped_column(ForeignKey("contexts.id", ondelete="SET NULL"), nullable=True)
    solution: Mapped[str] = mapped_column(Text, default="")  # разбор решения
    gen: Mapped[str] = mapped_column(Text, default="")  # переменные задачи с параметрами

    bank: Mapped[Bank] = relationship(back_populates="questions")
    context: Mapped[Context | None] = relationship()
    options: Mapped[list["Option"]] = relationship(
        back_populates="question", cascade="all, delete-orphan", order_by="Option.id"
    )

    @property
    def correct_option(self) -> "Option | None":
        return next((o for o in self.options if o.is_correct), None)

    @property
    def legacy(self) -> bool:
        """Обычный вопрос с одним ответом без параметров — проходит по старой схеме."""
        return (self.qtype or "single") == "single" and not self.gen

    @property
    def max_points(self) -> int:
        from .grading import max_points
        return max_points(self.qtype or "single")


class Option(Base):
    __tablename__ = "options"
    id: Mapped[int] = mapped_column(primary_key=True)
    question_id: Mapped[int] = mapped_column(ForeignKey("questions.id", ondelete="CASCADE"), index=True)
    text: Mapped[str] = mapped_column(Text)
    is_correct: Mapped[bool] = mapped_column(Boolean, default=False)
    match: Mapped[str] = mapped_column(Text, default="")  # правая часть пары (задания на соответствие)

    question: Mapped[Question] = relationship(back_populates="options")


class Test(Base):
    """Тест/тренинг, собираемый случайной выборкой из банка."""
    __tablename__ = "tests"
    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(200))
    bank_id: Mapped[int] = mapped_column(ForeignKey("banks.id", ondelete="CASCADE"))
    mode: Mapped[str] = mapped_column(String(16), default="exam")  # exam | training
    topic: Mapped[str] = mapped_column(String(200), default="")  # пусто = все темы
    num_questions: Mapped[int] = mapped_column(Integer, default=20)
    time_limit: Mapped[int] = mapped_column(Integer, default=0)  # минут, 0 = без ограничения
    max_attempts: Mapped[int] = mapped_column(Integer, default=1)  # 0 = без ограничения
    groups: Mapped[str] = mapped_column(String(500), default="")  # через запятую; пусто = все
    access_code: Mapped[str] = mapped_column(String(32), default="")  # пусто = без кода
    show_review: Mapped[bool] = mapped_column(Boolean, default=False)  # разбор ответов после теста
    shuffle_options: Mapped[bool] = mapped_column(Boolean, default=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    # контроль (прокторинг)
    proctor_mode: Mapped[str] = mapped_column(String(16), default="off")  # off | log | warn | finish
    proctor_limit: Mapped[int] = mapped_column(Integer, default=3)  # нарушений до автозавершения
    require_fullscreen: Mapped[bool] = mapped_column(Boolean, default=False)
    block_copy: Mapped[bool] = mapped_column(Boolean, default=False)
    single_session: Mapped[bool] = mapped_column(Boolean, default=False)  # одно устройство на попытку
    question_time: Mapped[int] = mapped_column(Integer, default=0)  # секунд на вопрос, 0 = без лимита
    no_backtrack: Mapped[bool] = mapped_column(Boolean, default=False)  # без возврата к прошлым вопросам
    require_seb: Mapped[bool] = mapped_column(Boolean, default=False)  # только через Safe Exam Browser
    seb_config_key: Mapped[str] = mapped_column(String(128), default="")  # Config Key из SEB Config Tool
    composition: Mapped[str] = mapped_column(String(16), default="")  # "" — случайно; "ent" — как ЕНТ

    bank: Mapped[Bank] = relationship(back_populates="tests")
    attempts: Mapped[list["Attempt"]] = relationship(back_populates="test", cascade="all, delete-orphan")
    # если список не пуст — тест доступен только этим студентам (группы игнорируются)
    students: Mapped[list["User"]] = relationship(secondary=test_students, order_by="User.full_name")

    @property
    def group_list(self) -> list[str]:
        return [g.strip() for g in self.groups.split(",") if g.strip()]

    def allows(self, user: "User") -> bool:
        if self.students:
            return any(u.id == user.id for u in self.students)
        return not self.group_list or user.group_name in self.group_list

    @property
    def is_training(self) -> bool:
        return self.mode == "training"

    @property
    def proctored(self) -> bool:
        return self.proctor_mode != "off"

    @property
    def is_ent(self) -> bool:
        return self.composition == "ent"

    @property
    def sequential(self) -> bool:
        """Вопросы идут строго по очереди, вернуться нельзя (всегда при лимите на вопрос)."""
        return self.no_backtrack or self.question_time > 0


class Attempt(Base):
    __tablename__ = "attempts"
    id: Mapped[int] = mapped_column(primary_key=True)
    test_id: Mapped[int] = mapped_column(ForeignKey("tests.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    started_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    deadline: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="in_progress")  # in_progress | finished
    score: Mapped[int] = mapped_column(Integer, default=0)
    total: Mapped[int] = mapped_column(Integer, default=0)
    client_ip: Mapped[str] = mapped_column(String(64), default="")
    violations: Mapped[int] = mapped_column(Integer, default=0)
    session_token: Mapped[str] = mapped_column(String(64), default="")  # привязка к устройству

    test: Mapped[Test] = relationship(back_populates="attempts")
    user: Mapped[User] = relationship(back_populates="attempts")
    items: Mapped[list["AttemptItem"]] = relationship(
        back_populates="attempt", cascade="all, delete-orphan", order_by="AttemptItem.position"
    )
    events: Mapped[list["AttemptEvent"]] = relationship(
        back_populates="attempt", cascade="all, delete-orphan", order_by="AttemptEvent.id"
    )

    @property
    def percent(self) -> float:
        return round(100 * self.score / self.total, 1) if self.total else 0.0

    @property
    def answered(self) -> int:
        return sum(1 for i in self.items if i.answered)


class AttemptItem(Base):
    """Вопрос в конкретной попытке: фиксирует порядок вариантов и ответ студента."""
    __tablename__ = "attempt_items"
    id: Mapped[int] = mapped_column(primary_key=True)
    attempt_id: Mapped[int] = mapped_column(ForeignKey("attempts.id", ondelete="CASCADE"), index=True)
    position: Mapped[int] = mapped_column(Integer)
    question_id: Mapped[int] = mapped_column(ForeignKey("questions.id", ondelete="CASCADE"))
    option_order: Mapped[str] = mapped_column(String(500))  # id вариантов через запятую
    selected_option_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    is_correct: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    answered_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    shown_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)  # когда вопрос впервые показан
    locked: Mapped[bool] = mapped_column(Boolean, default=False)  # пройден (в режиме без возврата)
    payload: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON-снимок задания (новые типы, параметры)
    response: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON-ответ (новые типы)
    points: Mapped[int] = mapped_column(Integer, default=0)
    max_points: Mapped[int] = mapped_column(Integer, default=1)

    attempt: Mapped[Attempt] = relationship(back_populates="items")
    question: Mapped[Question] = relationship()

    @property
    def ordered_options(self) -> list[Option]:
        by_id = {o.id: o for o in self.question.options}
        ids = [int(x) for x in self.option_order.split(",") if x]
        return [by_id[i] for i in ids if i in by_id]

    @property
    def answered(self) -> bool:
        return self.selected_option_id is not None or bool(self.response)

    @property
    def view(self) -> dict:
        from .items import attempt_item_view
        return attempt_item_view(self)


EVENT_LABELS = {
    "start": "начал тест",
    "resume": "продолжил попытку",
    "load": "открыл страницу теста",
    "unload": "закрыл или перезагрузил страницу",
    "away": "ушёл со страницы теста",
    "closed": "страница теста была закрыта",
    "fullscreen_exit": "вышел из полноэкранного режима",
    "fullscreen_unsupported": "устройство не поддерживает полноэкранный режим",
    "copy": "попытка копирования",
    "other_device": "попытка открыть тест с другого устройства",
    "device_reset": "преподаватель разрешил другое устройство",
    "finish": "сдал тест",
    "timeout": "время вышло — автосдача",
    "auto_finish": "тест завершён из-за нарушений",
    "q_timeout": "время на вопрос истекло",
    "no_seb": "попытка открыть тест не через Safe Exam Browser",
    "forced": "преподаватель завершил попытку",
}
VIOLATION_KINDS = {"away", "closed", "fullscreen_exit"}


class AttemptEvent(Base):
    """Журнал попытки: начало, уходы со страницы, выход из полноэкранного режима и т.п."""
    __tablename__ = "attempt_events"
    id: Mapped[int] = mapped_column(primary_key=True)
    attempt_id: Mapped[int] = mapped_column(ForeignKey("attempts.id", ondelete="CASCADE"), index=True)
    ts: Mapped[datetime] = mapped_column(DateTime, default=now)
    kind: Mapped[str] = mapped_column(String(32))
    duration: Mapped[int | None] = mapped_column(Integer, nullable=True)  # секунд
    question_pos: Mapped[int | None] = mapped_column(Integer, nullable=True)
    is_violation: Mapped[bool] = mapped_column(Boolean, default=False)

    attempt: Mapped[Attempt] = relationship(back_populates="events")

    @property
    def label(self) -> str:
        return EVENT_LABELS.get(self.kind, self.kind)


class PracticeItem(Base):
    """Задание в тренажёре: снимок (порядок вариантов, числа задачи с параметрами) и ответ ученика."""
    __tablename__ = "practice_items"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    question_id: Mapped[int] = mapped_column(ForeignKey("questions.id", ondelete="CASCADE"), index=True)
    bank_id: Mapped[int] = mapped_column(Integer, index=True)
    topic: Mapped[str] = mapped_column(String(200), default="")
    mode: Mapped[str] = mapped_column(String(16), default="topic")  # topic | mistakes | mix
    payload: Mapped[str] = mapped_column(Text)
    response: Mapped[str | None] = mapped_column(Text, nullable=True)
    points: Mapped[int] = mapped_column(Integer, default=0)
    max_points: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    answered_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    question: Mapped[Question] = relationship()

    @property
    def correct(self) -> bool:
        return self.answered_at is not None and self.points == self.max_points

    @property
    def view(self) -> dict:
        from .items import practice_item_view
        return practice_item_view(self)


class Setting(Base):
    """Настройки системы (ключ — значение), меняются в панели преподавателя."""
    __tablename__ = "settings"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(Text, default="")


class AiUsage(Base):
    """Сколько запросов к ИИ-помощнику сделал пользователь за день (для дневного лимита)."""
    __tablename__ = "ai_usage"
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    day: Mapped[str] = mapped_column(String(10), primary_key=True)  # ГГГГ-ММ-ДД
    count: Mapped[int] = mapped_column(Integer, default=0)
