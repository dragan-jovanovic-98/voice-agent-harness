"""A made-up booking vendor with an awkward API, kept in memory.

It stands in for software we don't control. Compared with what the tools want:

    rooms      "resources", with a category code instead of a room type
    times      text, in UTC: "2026-12-19T00:00:00Z" is 7 PM the day before in Toronto
    prices     dollars per half hour, as text
    retries    a "clientToken" field
    errors     a status and a code in a normal reply, not an exception

Nothing here knows about the agent. `legacy_adapter.py` does the translating.
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal


class NoResponse(Exception):
    """The connection dropped before the reply arrived."""


class LegacyVendor:
    def __init__(self, resources: list[dict], tax_percent: Decimal) -> None:
        self.resources = resources
        self.tax_percent = tax_percent
        self.reservations: list[dict] = []
        self.drop_next_reply = False  # save the reservation, then lose the reply

    def list_resources(self) -> list[dict]:
        return [dict(r) for r in self.resources]

    def search_reservations(self, resource_ref: str, from_utc: str, to_utc: str) -> list[dict]:
        # Text in this one fixed format sorts in time order.
        return [dict(r) for r in self.reservations if r["resourceRef"] == resource_ref
                and r["beginsAt"] < to_utc and from_utc < r["endsAt"]]

    def submit_reservation(self, body: dict) -> dict:
        token = body.get("clientToken")
        for r in self.reservations:
            if token and r["clientToken"] == token:
                return {"status": "OK", "replayed": True, "reservation": dict(r)}
        resource = next((r for r in self.resources if r["ref"] == body["resourceRef"]), None)
        if resource is None:
            return {"status": "ERR", "code": "E404_RESOURCE"}
        if self.search_reservations(body["resourceRef"], body["beginsAt"], body["endsAt"]):
            return {"status": "ERR", "code": "E409_OVERLAP"}
        net = Decimal(resource["halfHourRate"]) * body["halfHours"]
        gross = (net * (1 + self.tax_percent / 100)).quantize(Decimal("0.01"), ROUND_HALF_UP)
        saved = {
            "confirmation": f"LV{len(self.reservations) + 5001}",
            "resourceRef": body["resourceRef"], "beginsAt": body["beginsAt"],
            "endsAt": body["endsAt"], "contact": dict(body["contact"]),
            "grossAmount": str(gross), "clientToken": token,
        }
        self.reservations.append(saved)
        if self.drop_next_reply:
            self.drop_next_reply = False
            raise NoResponse
        return {"status": "OK", "replayed": False, "reservation": dict(saved)}
