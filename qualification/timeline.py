"""Capture operational evidence from the live process's existing stage logs."""
import re

from qualification.audit import require

PATTERNS = [
    ("llm_start", r"LLM request started: ([a-z][a-z0-9_]*)(?=\s|$)"),
    ("llm_end", r"LLM request finished: ([a-z][a-z0-9_]*)(?=\s|$)"),
    ("json_repair", r"JSON syntax repaired: (P2|P4|P5|D1|D3) \("),
    ("llm_error", r"LLM request failed .*"),
    ("beat_accepted", r"Beat (\d+) accepted;"),
    ("render_start", r"G3: rendering/collecting segment (\d+)/"),
    ("render_commit", r"G4: committed segment (\d+):"),
    ("lease_acquire", r"GPU lease acquired: (local|comfy)"),
    ("lease_release", r"GPU lease releasing: (local|comfy)"),
    ("provider_response", r"LLM provider response: (remote|local)"),
    ("injected_failover", r"Remote inference unavailable; waiting for local GPU: .*503.*qualification_fault"),
    ("failover", r"Remote inference unavailable; waiting for local GPU:"),
    ("intentional_crash", r"QUALIFICATION: intentional process loss"),
    ("traceback", r"Traceback \(most recent call last\):"),
]


def event_for(line, phase, timestamp):
    for event, pattern in PATTERNS:
        match = re.match(pattern, line)
        if match:
            value = match.group(1) if match.lastindex else None
            if value is not None and value.isdecimal():
                value = int(value)
            return {"event": event, "phase": phase, "t": timestamp, "value": value}
    return None


def measure(events):
    overlaps = []
    calls = []
    renders = []
    llm = None
    active_render = {}
    accepted = 0
    phase = None
    for e in events:
        if phase != e["phase"]:
            llm, active_render, accepted = None, {}, 0
            phase = e["phase"]
        kind, value = e["event"], e["value"]
        if kind == "beat_accepted":
            accepted = value
        elif kind == "llm_start":
            llm = (e["t"], value, accepted + 1, phase)
        elif kind == "llm_end" and llm and value == llm[1]:
            calls.append((*llm, e["t"]))
            llm = None
        elif kind == "llm_error":
            llm = None
        elif kind == "render_start":
            active_render[value] = e["t"]
        elif kind == "render_commit" and value in active_render:
            renders.append((active_render.pop(value), value, phase, e["t"]))
    for start, purpose, beat, phase, end in calls:
        if purpose not in ("director_h3", "director_h3_validation"):
            continue
        for rstart, segment, rphase, rend in renders:
            overlap = min(end, rend) - max(start, rstart)
            if phase == rphase and segment < beat and overlap > 0:
                overlaps.append({"beat": beat, "segment": segment, "stage": purpose,
                                 "seconds": round(overlap, 3)})
    return {"overlaps": overlaps,
            "overlap_seconds": round(sum(x["seconds"] for x in overlaps), 3),
            "tracebacks": sum(e["event"] == "traceback" for e in events),
            "json_repairs": {stage: sum(e["event"] == "json_repair" and e["value"] == stage for e in events)
                             for stage in ("P2", "P4", "P5", "D1", "D3")},
            "llm_errors": sum(e["event"] == "llm_error" for e in events),
            "remote_responses": sum(e["event"] == "provider_response" and e["value"] == "remote" for e in events),
            "local_responses": sum(e["event"] == "provider_response" and e["value"] == "local" for e in events),
            "failovers": sum(e["event"] in ("injected_failover", "failover") for e in events)}


def verify_failover(events, proxy):
    injected = [row for row in proxy if row["injected"]]
    require(len(injected) == 1 and injected[0]["status"] == 503, "Expected one injected HTTP 503")
    n = injected[0]["request"]
    require(any(row["request"] < n and row["status"] == 200 for row in proxy)
            and any(row["request"] > n and row["status"] == 200 for row in proxy),
            "Remote success before and after outage was not observed")
    require(sum(e["event"] == "injected_failover" for e in events) == 1
            and not any(e["event"] == "failover" for e in events),
            "Outage evidence must identify exactly the injected failure")
    active = None
    accepted = 0
    fault = False
    local_response = False
    local_released = False
    comfy_after_local = False
    for e in events:
        kind, value = e["event"], e["value"]
        if kind == "beat_accepted":
            accepted = value
        elif kind == "injected_failover":
            require(accepted >= 1, "Inject outage after the first accepted beat")
            fault = True
        elif kind == "lease_acquire":
            require(active is None, "GPU lease overlap observed")
            active = value
            if value == "comfy" and local_released:
                comfy_after_local = True
        elif kind == "lease_release":
            require(active == value, "Unbalanced GPU lease")
            if value == "local" and local_response:
                local_released = True
            active = None
        elif kind == "provider_response" and value == "local":
            require(active == "local" and fault, "Local response outside failover GPU lease")
            local_response = True
    require(active is None and fault and local_response and comfy_after_local,
            "Complete local inference and subsequent ComfyUI handoff not observed")
    return {"injected_request": n, "local_response": True, "comfy_after_local": True,
            "leases_balanced": True, "proxy": proxy}
