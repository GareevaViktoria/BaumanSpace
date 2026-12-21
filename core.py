"""Фасад приложения: собирает конфигурацию, БД и сервисы в одном объекте."""
from __future__ import annotations

import os
from collections.abc import Callable
from datetime import datetime

from .applog import get_logger, setup_logging
from .config import Config, load_config
from .database import Database
from .services.auth import AuthService
from .services.backup import BackupService
from .services.booking import BookingService
from .services.catalog import CatalogService
from .services.equipment import EquipmentRequestService
from .services.journal import Journal
from .services.reports import ReportService
from .services.schedule_import import ScheduleImporter
from .state import AppState
from .templates import load_templates, save_templates


class AppCore:
    def __init__(self, cfg: Config | None = None, db_path: str | None = None,
                 clock: Callable[[], datetime] = datetime.now, log: bool = True):
        self.cfg = cfg or load_config()
        self.clock = clock
        if log:
            setup_logging(self.cfg.abs_path(self.cfg.log_file))
        self.log = get_logger()
        self.db = Database(db_path or self.cfg.abs_path(self.cfg.database))
        self.journal = Journal(self.db, clock)
        self.auth = AuthService(self.db, self.cfg, self.journal, clock)
        self.catalog = CatalogService(self.db, self.journal, clock, self.cfg.number_letters,
                                      self.cfg.default_building)
        self.bookings = BookingService(self.db, self.cfg, self.journal, clock, self.catalog)
        self.equipment = EquipmentRequestService(self.db, self.journal, clock)
        self.bookings.on_closed = self.equipment.cancel_for_booking
        self.catalog.on_block_added = self.bookings.block_conflicts
        self.importer = ScheduleImporter(self.db, self.journal, clock, self.catalog)
        self.importer.on_conflicts = self.bookings.notify_conflicts
        self.reports = ReportService(self.db, self.cfg)
        self.backup = BackupService(self.db, self.journal)
        self.templates_path = self.cfg.abs_path("templates.json")
        self.templates = load_templates(self.templates_path)
        self.state = AppState(self.cfg.abs_path(os.path.join(os.path.dirname(self.cfg.database) or ".",
                                                             "state.json")))

    def save_templates(self) -> None:
        """Записать изменённые типовые комментарии в templates.json; ошибка записи только в лог."""
        try:
            save_templates(self.templates_path, self.templates)
        except OSError:
            self.log.exception("Не удалось сохранить типовые комментарии")
