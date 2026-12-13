"""Ежедневные задания. Все изменения SQLite выполняет главный поток бота."""
from datetime import datetime, timedelta, time, timezone
import logging

from core.events import EventType
from core.executor import execute
from core.router import Reply

LOCAL = timezone(timedelta(hours=3))  # Волгоград; не зависит от настроек Windows
logger = logging.getLogger(__name__)


class Scheduler:
    """Часы вызывают зарегистрированный сервис. Внутри нет логики выбора фильма."""

    def __init__(self, settings, router, db, send, action, clock=None):
        """Связывает задачу с часами, разрешёнными получателями и таблицами расписания."""
        self.db, self.router, self.send = db, router, send
        self.conn = db.connection
        self.clock = clock or (lambda: datetime.now(LOCAL))
        self.action = action
        self.refresh, self.prepare = router.scheduled[action]
        self.allowed = settings.allowed_user_id
        self.users = tuple(uid for uid in settings.morning_users
                           if self.allowed is None or uid == self.allowed)
        self.at = time.fromisoformat(settings.morning_time)
        # 0 — общая загрузка данных. Реальные ID пользователей всегда положительны.
        self.conn.executescript("""
            CREATE TABLE IF NOT EXISTS notification_settings(
                vk_id INTEGER PRIMARY KEY, stopped INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS scheduled_runs(
                action TEXT, day TEXT, vk_id INTEGER, status TEXT, attempts INTEGER,
                next_try INTEGER, PRIMARY KEY(action, day, vk_id));
        """)
        for job in router.daily_jobs:
            job.bind(self)
        if router.action_for("стоп") is None:
            router.register(("стоп",), self.stop, action="schedule.stop")
            router.register(("возобновить",), self.resume, action="schedule.resume")
            router.register(("расписание",), self.status, action="schedule.status")

    def active(self, uid):
        """Запрет человека важнее списка в настройках."""
        return uid in self.users and not self.conn.execute(
            "SELECT 1 FROM notification_settings WHERE vk_id=? AND stopped=1", (uid,)
        ).fetchone()

    def set_stop(self, uid, stopped):
        """Сохраняет выбор человека сразу, независимо от результата отправки ответа."""
        # Решение пользователя сохраняется даже при сбое отправки подтверждения.
        with self.conn:
            self.conn.execute("INSERT OR REPLACE INTO notification_settings VALUES (?,?)",
                              (uid, int(stopped)))

    def stop(self, uid):
        """Отключает будущие автоматические отправки, сохраняя ручные команды."""
        self.set_stop(uid, True)
        return Reply("Автоматические сообщения отключены. Команды доступны. Для включения — «возобновить».")

    def resume(self, uid):
        """Снимает отказ только для пользователей, которых разрешил владелец бота."""
        if uid in self.users:
            self.set_stop(uid, False)
        return self.status(uid)

    def status(self, uid):
        """Сообщает текущее состояние подписки и время проверки новинок."""
        if uid not in self.users:
            return Reply("Для тебя расписание не настроено. Доступна команда «новинки».")
        if not self.active(uid):
            return Reply("Рассылка остановлена. Для включения — «возобновить».")
        return Reply(f"Новинки ежедневно в {self.at:%H:%M} по Волгограду, если есть подходящая премьера. Проверяем и цифровой выход по подпискам.")

    def _save(self, day, uid, status, attempts=0, retry=None, error=None):
        """Итог дня отделён от диагностического журнала: чистка логов не повторит рассылку."""
        with self.conn:
            self.conn.execute("INSERT OR REPLACE INTO scheduled_runs VALUES (?,?,?,?,?,?)",
                              (self.action, day, uid, status, attempts, retry))
        labels = {"ready":"Каталог готов", "retry":"Обновление отложено",
                  "failed":"Не удалось обновить каталог", "empty":"Нет новых карточек",
                  "sent":"Отправлено", "expired":"Окно отправки закрыто",
                  "uncertain":"Отправка не подтверждена", "denied":"Отправка запрещена",
                  "processing":"Начата отправка", "error":"Сбой обработки"}
        self.db.log_event(EventType("расписание", labels[status]), vk_id=uid or None,
                          action=self.action, trigger_kind="schedule", source_error=error,
                          run_id=f"{self.action}:{day}:{uid}")

    def tick(self):
        """Один шаг: обновление либо один адресат. Между шагами обрабатываются команды."""
        now = self.clock()
        self._morning(now)
        # У дополнительных заданий свой журнал. Пустая утренняя выдача их не отменяет.
        start = datetime.combine(now.date(), self.at, LOCAL)
        if start <= now < start + timedelta(hours=2):
            for job in self.router.daily_jobs:
                job.tick(now)

    def _morning(self, now):
        """Один шаг рассылки новинок. Возврат отсюда не останавливает другие задачи."""
        day = now.date().isoformat()
        start = datetime.combine(now.date(), self.at, LOCAL)
        end = start + timedelta(hours=2)
        if now < start - timedelta(minutes=15):
            return
        runs = {r["vk_id"]: r for r in self.conn.execute(
            "SELECT * FROM scheduled_runs WHERE action=? AND day=?", (self.action, day))}
        pending = [uid for uid in self.users if uid not in runs and self.active(uid)]
        if not pending:
            return
        if now >= end:
            for uid in pending:
                self._save(day, uid, "expired")
            return
        batch = runs.get(0)
        if not batch or batch["status"] != "ready":
            if batch and (batch["status"] != "retry" or now.timestamp() < batch["next_try"]):
                return
            attempt = batch["attempts"] + 1 if batch else 1
            try:
                error = self.refresh(now).source_error
            except Exception as exc:
                error = type(exc).__name__
            if not error:
                self._save(day, 0, "ready", attempt)
            elif attempt >= 3 or error in {"HTTP_401", "HTTP_403", "HTTP_429"}:
                self._save(day, 0, "failed", attempt, error=error)
            else:
                delay = (5, 20)[attempt - 1]
                self._save(day, 0, "retry", attempt, int(now.timestamp()) + delay * 60, error)
            return
        if now < start:
            return
        uid = pending[0]
        sending = False
        try:
            reply = self.prepare(uid, now)
            if not reply.cards:
                self._save(day, uid, "empty")
                return
            if not self.active(uid) or not start <= self.clock() < end:
                return
            # Перед сетью сохраняем намерение. При аварии не рискуем автоматически
            # повторять уже принятую VK карточку. Остальные адресаты продолжат работу.
            self._save(day, uid, "processing", 1)
            sending = True
            key = "morning:" + day
            execute(self.router, self.db, self.send, user_id=uid, action=self.action,
                    allowed_user_id=self.allowed, run_key=key, scheduled_reply=reply)
            self._save(day, uid, "sent", 1)
        except Exception as exc:
            if getattr(exc, "code", None) in (900, 901, 902):
                self.set_stop(uid, True)
                state = "denied"
            else:
                state = "uncertain" if sending else "error"
            self._save(day, uid, state, 1, error=type(exc).__name__)
