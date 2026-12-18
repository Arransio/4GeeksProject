"""SQLite-backed incident domain service with an append-only audit log."""

from __future__ import annotations

import sqlite3
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any


class IncidentNotFound(LookupError):
    """Raised when an incident identifier does not exist."""


class InvalidIncident(ValueError):
    """Raised when incident data or a state transition is invalid."""


@dataclass(frozen=True)
class IncidentCatalogs:
    types: tuple[str, ...]
    severities: tuple[str, ...]
    channels: tuple[str, ...]
    areas: tuple[str, ...]
    statuses: tuple[str, ...]
    closed_statuses: tuple[str, ...]
    initial_status: str
    transitions: dict[str, tuple[str, ...]]

    def validate(self) -> None:
        expected = {
            "types": ("system_outage", "billing_issue", "compliance_concern", "staffing_gap", "data_integrity", "vendor_sla_breach"),
            "severities": ("critical", "high", "medium", "low"),
            "channels": ("internal_ticket", "phone", "monitoring_alert", "compliance_escalation", "dashboard"),
            "areas": ("clinical_operations", "patient_experience", "revenue_cycle", "compliance", "people_and_workforce", "technology"),
            "statuses": ("open", "assigned", "in_progress", "resolved", "closed", "reopened"),
        }
        actual = {
            "types": self.types,
            "severities": self.severities,
            "channels": self.channels,
            "areas": self.areas,
            "statuses": self.statuses,
        }
        for catalog_name, approved in expected.items():
            if set(actual[catalog_name]) != set(approved) or len(actual[catalog_name]) != len(approved):
                raise ValueError(f"Catalog '{catalog_name}' does not match the approved HealthCore values")

        values = {
            "types": self.types,
            "severities": self.severities,
            "channels": self.channels,
            "areas": self.areas,
            "statuses": self.statuses,
        }
        for catalog_name, catalog_values in values.items():
            if not catalog_values or any(not item for item in catalog_values):
                raise ValueError(f"Catalog '{catalog_name}' must contain values")
            if len(set(catalog_values)) != len(catalog_values):
                raise ValueError(f"Catalog '{catalog_name}' contains duplicates")
        if self.initial_status not in self.statuses:
            raise ValueError("Initial status must belong to the status catalog")
        if not self.closed_statuses or not set(self.closed_statuses).issubset(self.statuses):
            raise ValueError("Closed statuses must be a non-empty subset of statuses")
        if self.initial_status in self.closed_statuses:
            raise ValueError("Initial status cannot be closed")
        if set(self.transitions) - set(self.statuses):
            raise ValueError("Transition source is not in the status catalog")
        if any(
            destination not in self.statuses
            for destinations in self.transitions.values()
            for destination in destinations
        ):
            raise ValueError("Transition destination is not in the status catalog")

    def as_dict(self) -> dict[str, Any]:
        return {
            "types": list(self.types),
            "severities": list(self.severities),
            "channels": list(self.channels),
            "areas": list(self.areas),
            "statuses": list(self.statuses),
            "closed_statuses": list(self.closed_statuses),
            "initial_status": list(self.statuses)[0],
            "transitions": {
                status: list(destinations)
                for status, destinations in self.transitions.items()
            },
        }


class IncidentService:
    """Manage incidents and audit all responsibility and status changes."""

    def __init__(self, database_path: str, catalogs: IncidentCatalogs) -> None:
        catalogs.validate()
        self.catalogs = catalogs
        self._connection = sqlite3.connect(database_path, check_same_thread=False)
        self._connection.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        self._create_schema()
        self._migrate_schema()

    def close(self) -> None:
        with self._lock:
            self._connection.close()

    def _create_schema(self) -> None:
        with self._connection:
            self._connection.executescript(
                """
                PRAGMA foreign_keys = ON;
                CREATE TABLE IF NOT EXISTS incidents (
                    incident_id TEXT PRIMARY KEY,
                    clinic_location TEXT,
                    country TEXT NOT NULL,
                    channel TEXT NOT NULL,
                    type TEXT NOT NULL,
                    severity TEXT NOT NULL,
                    responsible_area TEXT NOT NULL,
                    title TEXT NOT NULL,
                    description TEXT NOT NULL,
                    status TEXT NOT NULL,
                    assigned_to TEXT,
                    patient_ref TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS incident_events (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    incident_id TEXT NOT NULL REFERENCES incidents(incident_id),
                    event_type TEXT NOT NULL,
                    field_name TEXT,
                    old_value TEXT,
                    new_value TEXT,
                    actor TEXT NOT NULL,
                    occurred_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS incident_events_timeline
                    ON incident_events(incident_id, event_id);
                CREATE TRIGGER IF NOT EXISTS incident_events_no_update
                BEFORE UPDATE ON incident_events
                BEGIN
                    SELECT RAISE(ABORT, 'incident audit events are immutable');
                END;
                CREATE TRIGGER IF NOT EXISTS incident_events_no_delete
                BEFORE DELETE ON incident_events
                BEGIN
                    SELECT RAISE(ABORT, 'incident audit events are immutable');
                END;
                """
            )

    def _migrate_schema(self) -> None:
        columns = {
            row[1]
            for row in self._connection.execute("PRAGMA table_info(incidents)").fetchall()
        }
        migrations = {
            "clinic_location": "ALTER TABLE incidents ADD COLUMN clinic_location TEXT",
            "country": "ALTER TABLE incidents ADD COLUMN country TEXT NOT NULL DEFAULT 'us'",
            "channel": "ALTER TABLE incidents ADD COLUMN channel TEXT NOT NULL DEFAULT 'dashboard'",
            "type": "ALTER TABLE incidents ADD COLUMN type TEXT NOT NULL DEFAULT 'system_outage'",
            "assigned_to": "ALTER TABLE incidents ADD COLUMN assigned_to TEXT",
            "patient_ref": "ALTER TABLE incidents ADD COLUMN patient_ref TEXT",
        }
        with self._connection:
            for column, statement in migrations.items():
                if column not in columns:
                    self._connection.execute(statement)
            if "incident_type" in columns and "type" in columns:
                self._connection.execute(
                    "UPDATE incidents SET type = incident_type WHERE type = 'system_outage'"
                )

    @staticmethod
    def _timestamp() -> str:
        return datetime.now(timezone.utc).isoformat(timespec="seconds")

    @staticmethod
    def _require_text(field_name: str, value: str, actor: bool = False) -> str:
        if not isinstance(value, str) or not value.strip():
            label = "Actor" if actor else field_name.replace("_", " ").capitalize()
            raise InvalidIncident(f"{label} is required")
        return value.strip()

    @staticmethod
    def _require_safe_text(field_name: str, value: str) -> str:
        text = IncidentService._require_text(field_name, value)
        prohibited = (
            r"(?i)\bpatient\b",
            r"(?i)\bmrn\b",
            r"(?i)medical\s*record",
            r"(?i)date\s+of\s+birth",
            r"(?i)\bdob\b",
            r"(?i)\bssn\b",
            r"(?i)social\s+security",
        )
        import re
        if any(re.search(pattern, text) for pattern in prohibited):
            raise InvalidIncident(
                f"{field_name.replace('_', ' ').capitalize()} must not contain patient or regulated identifiers"
            )
        return text

    @staticmethod
    def _require_patient_ref(value: str | None) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str) or not value.strip():
            return None
        import re
        patient_ref = value.strip()
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", patient_ref):
            raise InvalidIncident("patient_ref must be an opaque alphanumeric token")
        return patient_ref

    @staticmethod
    def _require_country(value: str) -> str:
        if value not in ("us", "uk"):
            raise InvalidIncident(f"Unsupported country: {value}")
        return value

    @staticmethod
    def _require_catalog_value(field_name: str, value: str, choices: tuple[str, ...]) -> str:
        if value not in choices:
            raise InvalidIncident(f"Unsupported {field_name}: {value}")
        return value

    @staticmethod
    def _row_to_dict(row: sqlite3.Row) -> dict[str, str]:
        return dict(row)

    def _event(
        self,
        incident_id: str,
        event_type: str,
        actor: str,
        occurred_at: str,
        field_name: str | None = None,
        old_value: str | None = None,
        new_value: str | None = None,
    ) -> None:
        self._connection.execute(
            """INSERT INTO incident_events
               (incident_id, event_type, field_name, old_value, new_value, actor, occurred_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (incident_id, event_type, field_name, old_value, new_value, actor, occurred_at),
        )

    def create_incident(
        self,
        *,
        clinic_location: str | None,
        country: str,
        channel: str,
        type: str,
        severity: str,
        responsible_area: str,
        title: str,
        description: str,
        assigned_to: str | None,
        patient_ref: str | None,
        actor: str,
    ) -> dict[str, str]:
        values = {
            "clinic_location": self._require_text("clinic_location", clinic_location) if clinic_location else None,
            "country": self._require_country(country),
            "channel": self._require_catalog_value("channel", channel, self.catalogs.channels),
            "type": self._require_catalog_value("type", type, self.catalogs.types),
            "severity": self._require_catalog_value("severity", severity, self.catalogs.severities),
            "responsible_area": self._require_catalog_value("responsible_area", responsible_area, self.catalogs.areas),
            "title": self._require_safe_text("title", title),
            "description": self._require_safe_text("description", description),
            "assigned_to": self._require_text("assigned_to", assigned_to) if assigned_to else None,
            "patient_ref": self._require_patient_ref(patient_ref),
        }
        actor = self._require_text("actor", actor, actor=True)
        incident_id = f"INC-{uuid.uuid4().hex[:12].upper()}"
        occurred_at = self._timestamp()
        with self._lock, self._connection:
            self._connection.execute(
                """INSERT INTO incidents
                   (incident_id, clinic_location, country, channel, type, severity,
                    responsible_area, title, description, status, assigned_to, patient_ref,
                    created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    incident_id,
                    values["clinic_location"],
                    values["country"],
                    values["channel"],
                    values["type"],
                    values["severity"],
                    values["responsible_area"],
                    values["title"],
                    values["description"],
                    self.catalogs.initial_status,
                    values["assigned_to"],
                    values["patient_ref"],
                    occurred_at,
                    occurred_at,
                ),
            )
            self._event(incident_id, "created", actor, occurred_at)
        return self.get_incident(incident_id)

    def get_incident(self, incident_id: str) -> dict[str, str]:
        with self._lock:
            row = self._connection.execute(
                "SELECT * FROM incidents WHERE incident_id = ?", (incident_id,)
            ).fetchone()
        if row is None:
            raise IncidentNotFound(incident_id)
        return self._row_to_dict(row)

    def list_incidents(
        self,
        *,
        status: str | None = None,
        severity: str | None = None,
        responsible_area: str | None = None,
        country: str | None = None,
        type: str | None = None,
        channel: str | None = None,
        clinic_location: str | None = None,
    ) -> list[dict[str, str]]:
        filters = {
            "status": (status, self.catalogs.statuses),
            "severity": (severity, self.catalogs.severities),
            "responsible_area": (responsible_area, self.catalogs.areas),
            "type": (type, self.catalogs.types),
            "channel": (channel, self.catalogs.channels),
        }
        if country is not None:
            self._require_country(country)
            filters["country"] = (country, ("us", "uk"))
        if clinic_location is not None:
            filters["clinic_location"] = (clinic_location, (clinic_location,))
        where: list[str] = []
        parameters: list[str] = []
        for field_name, (value, choices) in filters.items():
            if value is not None:
                if field_name not in ("clinic_location",):
                    self._require_catalog_value(field_name, value, choices)
                where.append(f"{field_name} = ?")
                parameters.append(value)
        query = "SELECT * FROM incidents"
        if where:
            query += " WHERE " + " AND ".join(where)
        query += " ORDER BY created_at DESC, incident_id DESC"
        with self._lock:
            rows = self._connection.execute(query, parameters).fetchall()
        return [self._row_to_dict(row) for row in rows]

    def update_incident(self, incident_id: str, *, actor: str, **changes: str) -> dict[str, str]:
        editable = {
            "clinic_location", "country", "channel", "type", "severity",
            "title", "description", "patient_ref",
        }
        if not changes or set(changes) - editable:
            raise InvalidIncident(
                "Only entity fields except status, assigned_to, responsible_area, timestamps are editable"
            )
        actor = self._require_text("actor", actor, actor=True)
        for field_name in ("title", "description"):
            if field_name in changes:
                changes[field_name] = self._require_safe_text(field_name, changes[field_name])
        if "patient_ref" in changes:
            changes["patient_ref"] = self._require_patient_ref(changes["patient_ref"])
        if "country" in changes:
            changes["country"] = self._require_country(changes["country"])
        catalog_fields = {
            "type": self.catalogs.types,
            "severity": self.catalogs.severities,
            "channel": self.catalogs.channels,
        }
        for field_name, choices in catalog_fields.items():
            if field_name in changes:
                self._require_catalog_value(field_name, changes[field_name], choices)
        with self._lock, self._connection:
            incident = self._get_row(incident_id)
            occurred_at = self._timestamp()
            for field_name, new_value in changes.items():
                old_value = incident[field_name]
                if old_value == new_value:
                    continue
                self._connection.execute(
                    f"UPDATE incidents SET {field_name} = ?, updated_at = ? WHERE incident_id = ?",
                    (new_value, occurred_at, incident_id),
                )
                self._event(
                    incident_id,
                    "field_changed",
                    actor,
                    occurred_at,
                    field_name,
                    old_value,
                    new_value,
                )
        return self.get_incident(incident_id)

    def assign_incident(self, incident_id: str, *, responsible_area: str, actor: str) -> dict[str, str]:
        self._require_catalog_value("responsible area", responsible_area, self.catalogs.areas)
        actor = self._require_text("actor", actor, actor=True)
        with self._lock, self._connection:
            incident = self._get_row(incident_id)
            old_value = incident["responsible_area"]
            if old_value != responsible_area:
                occurred_at = self._timestamp()
                self._connection.execute(
                    "UPDATE incidents SET responsible_area = ?, updated_at = ? WHERE incident_id = ?",
                    (responsible_area, occurred_at, incident_id),
                )
                self._event(
                    incident_id,
                    "responsibility_changed",
                    actor,
                    occurred_at,
                    "responsible_area",
                    old_value,
                    responsible_area,
                )
        return self.get_incident(incident_id)

    def assign_person(self, incident_id: str, *, assigned_to: str | None, actor: str) -> dict[str, str]:
        actor = self._require_text("actor", actor, actor=True)
        new_assignee = self._require_text("assigned_to", assigned_to) if assigned_to else None
        with self._lock, self._connection:
            incident = self._get_row(incident_id)
            old_value = incident["assigned_to"]
            if old_value != new_assignee:
                occurred_at = self._timestamp()
                self._connection.execute(
                    "UPDATE incidents SET assigned_to = ?, updated_at = ? WHERE incident_id = ?",
                    (new_assignee, occurred_at, incident_id),
                )
                self._event(
                    incident_id,
                    "assignment_changed",
                    actor,
                    occurred_at,
                    "assigned_to",
                    old_value,
                    new_assignee,
                )
        return self.get_incident(incident_id)

    def transition_incident(
        self, incident_id: str, *, status: str, actor: str
    ) -> dict[str, str]:
        self._require_catalog_value("status", status, self.catalogs.statuses)
        actor = self._require_text("actor", actor, actor=True)
        with self._lock, self._connection:
            incident = self._get_row(incident_id)
            old_status = incident["status"]
            if status == "closed" and incident["severity"] == "critical" and old_status != "resolved":
                raise InvalidIncident("critical incidents must be resolved before closed")
            if status not in self.catalogs.transitions.get(old_status, ()):
                raise InvalidIncident(f"Transition not allowed: {old_status} -> {status}")
            occurred_at = self._timestamp()
            self._connection.execute(
                "UPDATE incidents SET status = ?, updated_at = ? WHERE incident_id = ?",
                (status, occurred_at, incident_id),
            )
            self._event(
                incident_id,
                "status_changed",
                actor,
                occurred_at,
                "status",
                old_status,
                status,
            )
        return self.get_incident(incident_id)

    def get_history(self, incident_id: str) -> list[dict[str, Any]]:
        self.get_incident(incident_id)
        with self._lock:
            rows = self._connection.execute(
                "SELECT * FROM incident_events WHERE incident_id = ? ORDER BY event_id",
                (incident_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def open_incidents_by_severity(self) -> dict[str, int]:
        terminal_statuses = {
            status for status in self.catalogs.closed_statuses
        }
        active_statuses = [
            status for status in self.catalogs.statuses if status not in terminal_statuses
        ]
        result = {severity: 0 for severity in self.catalogs.severities}
        if not active_statuses:
            return result
        placeholders = ", ".join("?" for _ in active_statuses)
        with self._lock:
            rows = self._connection.execute(
                f"""SELECT severity, COUNT(*) AS count FROM incidents
                    WHERE status IN ({placeholders}) GROUP BY severity""",
                active_statuses,
            ).fetchall()
        result.update({row["severity"]: row["count"] for row in rows})
        return result

    def _get_row(self, incident_id: str) -> sqlite3.Row:
        row = self._connection.execute(
            "SELECT * FROM incidents WHERE incident_id = ?", (incident_id,)
        ).fetchone()
        if row is None:
            raise IncidentNotFound(incident_id)
        return row

    def seed_incidents(self) -> int:
        if self.list_incidents():
            return 0
        seed = [
            ("US-East-01", "us", "dashboard", "system_outage", "critical", "technology", "Central EHR unavailable", "The central scheduling service is unavailable across the eastern network.", "Platform Command"),
            ("UK-London-01", "uk", "monitoring_alert", "compliance_concern", "critical", "compliance", "Access anomaly under review", "An abnormal access pattern requires the compliance response process.", "Claire Whitfield"),
            ("US-South-02", "us", "phone", "billing_issue", "high", "revenue_cycle", "Claims denial spike", "A payer-specific coding pattern is producing a sustained denial spike.", "Tom Callahan"),
            ("UK-Manchester-02", "uk", "internal_ticket", "data_integrity", "high", "technology", "Data synchronization delay", "A delayed integration is affecting operational reporting.", "James Osei"),
            ("US-West-03", "us", "dashboard", "staffing_gap", "medium", "people_and_workforce", "Coverage gap for evening shift", "A clinic shift has insufficient coverage for the scheduled service volume.", "Diane Foster"),
            ("UK-Birmingham-03", "uk", "phone", "vendor_sla_breach", "medium", "technology", "Vendor response window missed", "A contracted support vendor missed the agreed response window.", "James Osei"),
            ("US-North-04", "us", "internal_ticket", "billing_issue", "low", "revenue_cycle", "Dashboard label issue", "A billing dashboard label is cosmetic and does not affect processing.", "Tom Callahan"),
            ("US-Central-05", "us", "monitoring_alert", "system_outage", "high", "technology", "Appointment service degraded", "The appointment service is functional with intermittent latency.", "James Osei"),
            ("UK-Glasgow-04", "uk", "compliance_escalation", "compliance_concern", "medium", "compliance", "Vendor review deadline approaching", "A vendor assurance review has an approaching operational deadline.", "Claire Whitfield"),
            ("US-West-06", "us", "phone", "staffing_gap", "low", "people_and_workforce", "Single shift coverage issue", "One scheduled shift requires additional administrative coverage.", "Diane Foster"),
            ("US-South-07", "us", "dashboard", "data_integrity", "medium", "technology", "Reporting sync mismatch", "One reporting integration has a contained record synchronization mismatch.", "James Osei"),
            ("UK-London-05", "uk", "internal_ticket", "system_outage", "high", "clinical_operations", "Clinic portal recurrence", "The clinic portal outage recurred after an earlier recovery.", "Marcus Reid"),
        ]
        created = []
        for index, (clinic, country, channel, type_name, severity, area, title, description, assigned_to) in enumerate(seed):
            patient_ref = "PAT-OPQ-001" if index == 6 else None
            created.append(self.create_incident(
                clinic_location=clinic,
                country=country,
                channel=channel,
                type=type_name,
                severity=severity,
                responsible_area=area,
                title=title,
                description=description,
                assigned_to=assigned_to,
                patient_ref=patient_ref,
                actor="seed@healthcore.local",
            ))
        reopened = created[-1]
        reopened_id = reopened["incident_id"]
        for status in ("assigned", "in_progress", "resolved", "reopened"):
            self.transition_incident(reopened_id, status=status, actor="seed@healthcore.local")
        return len(created)