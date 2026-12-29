"""Read a consistent snapshot using the host investment ledger's own integrity check."""


def verified_events(ledger) -> tuple:
    """Freeze the event sequence before verifying the count and head against the host."""
    events = tuple(ledger.events())
    report = ledger.verify()
    if (not isinstance(report, dict) or report.get("valid") is not True
            or type(report.get("events")) is not int or report["events"] != len(events)
            or (events and (not report.get("fingerprint") or report["fingerprint"] != events[-1].event_hash))):
        raise ValueError("Ledger changed during verification or failed its integrity check")
    return events
