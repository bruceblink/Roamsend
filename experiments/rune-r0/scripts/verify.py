#!/usr/bin/env python3
"""Fail closed on missing probe evidence; never classify headless as native."""
import hashlib
import json
import math
import os
from pathlib import Path
import struct
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = ROOT / "evidence"
BINARY = ROOT / "target" / "debug" / "roamsend-rune-r0"

RUNE_URL = "https://github.com/anomalyco/rune.git"
RUNE_REV = "080b6271e3f0d3e15b2d7c0a718265217a6a8084"
COMPONENTS_URL = "https://github.com/bruceblink/rune-components.git"
COMPONENTS_REV = "df45f402049d00b9c6baaa0b568e03cffdf6d947"
COMPONENTS_VERSION = "0.1.0-rc.1"

def require(condition, message):
    """Reject invalid evidence even when Python runs with optimization enabled."""
    if not condition:
        raise RuntimeError(f"Invalid R0 evidence: {message}")


def run(name, command, timeout=60, separate_stderr=False, extra_env=None):
    log = EVIDENCE / (name + ".log")
    try:
        environment = os.environ.copy()
        if extra_env:
            for key, value in extra_env.items():
                if value is None:
                    environment.pop(key, None)
                else:
                    environment[key] = value
        p = subprocess.run([str(x) for x in command], cwd=ROOT, env=environment,
                           stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE if separate_stderr else subprocess.STDOUT,
                           text=True, timeout=timeout)
    except subprocess.TimeoutExpired as error:
        partial = "".join(
            part.decode(errors="replace") if isinstance(part, bytes) else part
            for part in (error.stdout, error.stderr)
            if part
        )
        log.write_text(partial, encoding="utf-8")
        raise
    diagnostics = "".join(part for part in (p.stdout, p.stderr) if part)
    log.write_text(diagnostics, encoding="utf-8")
    if p.returncode:
        raise RuntimeError(f"{name}: exit {p.returncode}: {diagnostics}")
    return p.stdout

def nodes(value):
    if isinstance(value, dict):
        if isinstance(value.get("key"), str):
            yield value
        for item in value.values():
            yield from nodes(item)
    elif isinstance(value, list):
        for item in value:
            yield from nodes(item)

def verify_package_sources(packages):
    rune_source = f"git+{RUNE_URL}?rev={RUNE_REV}#{RUNE_REV}"
    component_source = f"git+{COMPONENTS_URL}?rev={COMPONENTS_REV}#{COMPONENTS_REV}"
    expected = {
        "rune": (rune_source, "0.0.1"),
        "rune-kit-core": (rune_source, "0.0.1"),
        "rune-components": (component_source, COMPONENTS_VERSION),
        "rune-component-contracts": (component_source, COMPONENTS_VERSION),
    }
    for name, (source, version) in expected.items():
        matches = [p for p in packages if p["name"] == name]
        if len(matches) != 1:
            raise RuntimeError(f"{name}: expected one locked package, got {len(matches)}")
        actual = (matches[0]["source"], matches[0]["version"])
        if actual != (source, version):
            raise RuntimeError(f"{name}: expected {(source, version)}, got {actual}")
    allowed = {source for source, _ in expected.values()}
    unexpected = {p["source"] for p in packages
                  if (p["source"] or "").startswith("git+") and p["source"] not in allowed}
    if unexpected:
        raise RuntimeError(f"unexpected Git package sources: {sorted(unexpected)}")
    return expected


def verify_locked_sources():
    output = run(
        "metadata",
        ["cargo", "metadata", "--locked", "--format-version", "1"],
        separate_stderr=True,
    )
    expected = verify_package_sources(json.loads(output)["packages"])
    (EVIDENCE / "source-graph.txt").write_text(
        "\n".join(f"{name} {source} {version}" for name, (source, version) in expected.items()) + "\n",
        encoding="utf-8",
    )

def read_png(path):
    data = path.read_bytes()
    require(data[:8] == b"\x89PNG\r\n\x1a\n", path)
    require(len(data) >= 24 and data[8:12] == struct.pack(">I", 13), path)
    require(data[12:16] == b"IHDR", path)
    require(struct.unpack(">II", data[16:24]) == (560, 360), path)
    return hashlib.sha256(data).hexdigest()

def verify_text_inputs(snapshot):
    accessibility = list(nodes(snapshot.get("accessibility", {})))
    samples = (
        ("probe-editable", "Sample editable text", set(), {"set-value"}),
        ("probe-readonly", "Read-only sample text", {"read-only"}, set()),
        ("probe-disabled", "Disabled sample text", {"disabled", "read-only"}, set()),
    )
    result = {}
    for key, label, expected_states, expected_actions in samples:
        container = next((node for node in accessibility if node.get("key") == key), None)
        require(container is not None, f"missing accessibility container {key}")
        editor = next((node for node in nodes(container) if node.get("role") == "text-input"), None)
        require(editor is not None, f"missing text input under {key}")
        require(editor.get("name") == label, (key, editor.get("name"), label))
        states = set(editor.get("states", []))
        actions = set(editor.get("actions", []))
        require(expected_states <= states, (key, states))
        require(expected_actions <= actions, (key, actions))
        require(not ("set-value" in actions and states & {"disabled", "read-only"}), (key, editor))
        if key == "probe-readonly":
            require(editor.get("value") == "fixed local sample", editor)
            require("focus" in actions, editor)
        if key == "probe-disabled":
            require("focus" not in actions, editor)
        result[key] = {
            "name": editor.get("name"),
            "states": sorted(states),
            "set_value": "set-value" in actions,
        }
    return result

def verify_progress(snapshot, locale, expected_state, expected_value, expected_fraction):
    elements = snapshot.get("elements", [])
    progress_element = next(
        (node for node in elements if node.get("key") == "probe-progress"), None
    )
    require(progress_element is not None, "missing visible shared Progress element")
    require(progress_element.get("role") == "progressbar", progress_element)
    accessible = list(nodes(snapshot.get("accessibility", {})))
    progress = next(
        (node for node in accessible if node.get("key") == "probe-progress"), None
    )
    require(progress is not None, "missing Progress accessibility node")
    expected_label = "Synthetic progress" if locale == "en" else "合成进度"
    expected_button = "Advance progress" if locale == "en" else "切换进度"
    expected_help = (
        "Advance only the local synthetic progress example."
        if locale == "en" else "仅切换本地合成进度示例。"
    )
    expected_language = "en" if locale == "en" else "zh-Hans"
    require(progress.get("role") == "progress-indicator", progress)
    require(progress.get("name") == expected_label, progress)
    require(progress.get("value") == expected_value, progress)
    require(progress.get("language") == expected_language, progress)
    require(not {"click", "focus", "set-value"} & set(progress.get("actions", [])), progress)
    if expected_fraction is None:
        require("range" not in progress, progress)
    else:
        value_range = progress.get("range")
        require(isinstance(value_range, list) and len(value_range) >= 3, progress)
        require(math.isclose(value_range[0], expected_fraction, abs_tol=1e-9), progress)
        require(value_range[1:3] == [0.0, 1.0], progress)

    button = next(
        (node for node in accessible if node.get("key") == "probe-progress-advance"), None
    )
    require(button is not None, "missing progress advance accessibility control")
    require(button.get("role") == "button", button)
    require(button.get("name") == expected_button, button)
    require(button.get("description") == expected_help, button)
    require(button.get("language") == expected_language, button)
    require({"click", "focus"} <= set(button.get("actions", [])), button)

    fixture = next(
        (node for node in elements if node.get("key") == "probe-progress-fixture"), None
    )
    require(fixture is not None, "missing stable progress fixture row")
    visible_value = any(
        node.get("text") == expected_value
        and str(node.get("path", "")).startswith(progress_element.get("path", "") + "/")
        for node in elements
    )
    require(visible_value, (expected_value, progress_element))

    for node in elements:
        rect = node.get("rect")
        if isinstance(rect, list) and len(rect) == 4:
            x, y, width, height = rect
            require(x >= 0 and y >= 0 and x + width <= 560 and y + height <= 360, node)
    for node in (fixture, progress_element):
        bounds = node.get("bounds") or node.get("rect")
        require(isinstance(bounds, list) and len(bounds) == 4, node)
        x, y, width, height = bounds
        require(x >= 0 and y >= 0 and x + width <= 560 and y + height <= 360, node)
        require(x >= 16 and x + width <= 544, node)

    return {
        "locale": locale,
        "state": expected_state,
        "name": progress["name"],
        "value": progress["value"],
        "range": progress.get("range"),
        "button": button["name"],
    }

def headless():
    verify_locked_sources()
    evidence = {}
    for name, args, expected, inactive in (
        ("initial", [], "probe-toggle-off", "probe-toggle-on"),
        ("toggled", ["--script", ROOT / "scripts/toggle.json", "--at", "0.4"],
         "probe-toggle-on", "probe-toggle-off"),
    ):
        snap, tree = EVIDENCE / (name + ".png"), EVIDENCE / (name + ".json")
        snap.unlink(missing_ok=True)
        tree.unlink(missing_ok=True)
        run(name, [BINARY, "--size", "560x360", "--scale", "1",
                   "--snap", snap, "--tree", tree, *args],
            extra_env={"ROAMSEND_R0_LOCALE": None})
        snapshot = json.loads(tree.read_text(encoding="utf-8"))
        tree_nodes = list(snapshot.get("elements", []))
        keyset = {node["key"] for node in tree_nodes if isinstance(node.get("key"), str)}
        require({"probe-toggle", expected} <= keyset, keyset)
        toggle = next(node for node in tree_nodes if node.get("key") == "probe-toggle")
        require(toggle.get("role") == "switch", toggle)
        accessible_toggle = next(
            node for node in nodes(snapshot.get("accessibility", {}))
            if node.get("key") == "probe-toggle"
        )
        require(accessible_toggle.get("role") == "switch", accessible_toggle)
        require(("checked" in accessible_toggle.get("states", [])) == (name == "toggled"), accessible_toggle)
        text_inputs = verify_text_inputs(snapshot)
        progress = verify_progress(snapshot, "en", "unknown", "Waiting", None)
        state_nodes = [node for node in tree_nodes
                       if node.get("key") in {expected, inactive}]
        active_keys = {node["key"] for node in state_nodes if not node.get("inert", False)}
        require(active_keys == {expected}, state_nodes)
        layout_statuses = [node for node in tree_nodes if node.get("key") == "worker-status"]
        accessible_statuses = [
            node for node in nodes(snapshot.get("accessibility", {}))
            if node.get("key") == "worker-status"
        ]
        require(len(layout_statuses) == 1, layout_statuses)
        require(len(accessible_statuses) == 1, accessible_statuses)
        status = layout_statuses[0]
        accessible_status = accessible_statuses[0]
        require(status.get("role") == "status", status)
        require(status.get("label") in {
            "Tokio result pending",
            "Tokio result complete (42)",
        }, status)
        require(accessible_status.get("role") == "status", accessible_status)
        require(accessible_status.get("name") == status["label"], accessible_status)
        require("live-polite" in accessible_status.get("states", []), accessible_status)
        evidence[name] = {"png_sha256": read_png(snap),
                          "tree_sha256": hashlib.sha256(tree.read_bytes()).hexdigest(),
                          "worker_notice_label": status["label"],
                          "text_inputs": text_inputs,
                          "progress": progress}
    require(evidence["initial"]["png_sha256"] != evidence["toggled"]["png_sha256"], 'evidence["initial"]["png_sha256"] != evidence["toggled"]["png_sha256"]')

    progress_stages = [
        ("unknown", "Waiting", "等待进度", None),
        ("measured_zero", "0 / 100", "0 / 100", 0.0),
        ("measured_partial", "37 / 100", "37 / 100", 0.37),
        ("awaiting_verification", "Awaiting verification", "等待验证", 1.0),
        ("verified", "Verified", "已验证", 1.0),
        ("reset_unknown", "Waiting", "等待进度", None),
    ]
    cycle_evidence = {}
    for locale, env in (("en", {}), ("zh-Hans", {"ROAMSEND_R0_LOCALE": "zh-Hans"})):
        snapshots = []
        for index, (state, english, chinese, fraction) in enumerate(progress_stages):
            key = f"{locale}-{state}"
            snap, tree = EVIDENCE / f"progress-{key}.png", EVIDENCE / f"progress-{key}.json"
            snap.unlink(missing_ok=True)
            tree.unlink(missing_ok=True)
            args = [] if index == 0 else [
                "--script", ROOT / "scripts/progress-cycle.json",
                "--at", f"{0.25 + (index - 1) * 0.24:.2f}",
            ]
            run(key, [BINARY, "--size", "560x360", "--scale", "1",
                      "--snap", snap, "--tree", tree, *args],
                extra_env=env or {"ROAMSEND_R0_LOCALE": None})
            snapshot = json.loads(tree.read_text(encoding="utf-8"))
            expected_value = english if locale == "en" else chinese
            progress = verify_progress(snapshot, locale, state, expected_value, fraction)
            snapshots.append({
                **progress,
                "png_sha256": read_png(snap),
                "tree_sha256": hashlib.sha256(tree.read_bytes()).hexdigest(),
            })
        cycle_evidence[locale] = snapshots
    evidence["progress_cycles"] = cycle_evidence
    (EVIDENCE / "headless-result.json").write_text(json.dumps(evidence, indent=2) + "\n")

def verify_native_markers(output, mode):
    """Validate only the exact, mode-specific native lifecycle marker stream."""
    ready = "R0_NATIVE_WINDOW_READY"
    close = "R0_NATIVE_WINDOW_CLOSE"
    shutdown = "R0_NATIVE_SHUTDOWN"
    cancelled = "R0_NATIVE_WORKER_REAPED Cancelled"
    normal = [
        ready, "R0_NATIVE_TOKIO_PROJECTED", "R0_NATIVE_QUIT", shutdown,
        "R0_NATIVE_WORKER_REAPED Complete(42)",
    ]
    pre_ready = "R0_NATIVE_PRE_READY_CLOSE_REQUEST"
    expected = {
        "normal": [normal],
        "cancel": [[ready, "R0_NATIVE_CANCEL_QUIT", shutdown, cancelled]],
        "system-close": [[ready, close, shutdown, cancelled]],
        # The pinned backend can deliver readiness after accepted close,
        # including after shutdown. A late readiness marker does not prove
        # that no frame was rendered. It must precede the post-loop receipt.
        "pre-ready-close": [
            [pre_ready, close, shutdown, cancelled],
            [pre_ready, close, ready, shutdown, cancelled],
            [pre_ready, close, shutdown, ready, cancelled],
        ],
    }
    actual = [line for line in output.splitlines() if line.startswith("R0_NATIVE_")]
    if actual not in expected[mode]:
        raise RuntimeError(f"{mode}: invalid native marker sequence: {actual!r}")


def native():
    verify_locked_sources()
    output = run("native", [BINARY, "--native-smoke"], timeout=60)
    verify_native_markers(output, "normal")
    cancelled = run("native-cancel", [BINARY, "--native-cancel-smoke"], timeout=60)
    verify_native_markers(cancelled, "cancel")
    early = run("native-pre-ready-close", [BINARY, "--native-pre-ready-close-smoke"], timeout=60)
    verify_native_markers(early, "pre-ready-close")

SYSTEM_CLOSE_SCRIPT = """
on run argv
    set targetPID to item 1 of argv as integer
    tell application "System Events"
        set processMatches to every application process whose unix id is targetPID
        if (count of processMatches) is not 1 then error "Target process missing or ambiguous"
        set targetProcess to item 1 of processMatches
        tell targetProcess
            if (count of windows) is not 1 then error "Target window missing or ambiguous"
            set targetWindow to window 1
            if name of targetWindow is not "RoamSend Rune R0" then error "Unexpected target window"
            set closeControl to value of attribute "AXCloseButton" of targetWindow
            if not (exists closeControl) then error "No AXCloseButton"
            perform action "AXPress" of closeControl
        end tell
    end tell
    return "AX_CLOSE_PRESSED"
end run
"""


def native_system_close():
    """Optional, authorized macOS device check. Never clicks another window."""
    action_log = EVIDENCE / "native-system-close-action.log"
    action_log.unlink(missing_ok=True)
    verify_locked_sources()
    if sys.platform != "darwin":
        raise RuntimeError("system close check requires a macOS desktop")
    log = EVIDENCE / "native-system-close.log"
    with log.open("w", encoding="utf-8") as output:
        p = subprocess.Popen(
            [str(BINARY), "--native-system-close-smoke"],
            cwd=ROOT, stdout=output, stderr=subprocess.STDOUT,
        )
        try:
            deadline = time.monotonic() + 15
            while True:
                # A partial line or diagnostic mentioning readiness is not a receipt.
                *complete, pending = log.read_text().split("\n")
                markers = [line for line in complete if line.startswith("R0_NATIVE_")]
                if markers == ["R0_NATIVE_WINDOW_READY"] and not pending and p.poll() is None:
                    break
                if markers and markers != ["R0_NATIVE_WINDOW_READY"]:
                    raise RuntimeError("unexpected lifecycle before close action")
                if p.poll() is not None or time.monotonic() >= deadline:
                    raise RuntimeError("native window did not become ready")
                time.sleep(0.05)
            action = subprocess.run(
                ["osascript", "-e", SYSTEM_CLOSE_SCRIPT, str(p.pid)],
                capture_output=True, text=True, timeout=10, check=False,
            )
            (EVIDENCE / "native-system-close-diagnostics.log").write_text(action.stderr, encoding="utf-8")
            require(action.returncode == 0 and action.stdout.strip() == "AX_CLOSE_PRESSED", "System close button not verified; check local Accessibility permissions")
            require(p.wait(timeout=5) == 0, "Native process did not exit cleanly")
        finally:
            if p.poll() is None:
                # Reclaim only this probe's child on timeout/failure. This
                # fallback is never evidence of graceful closure.
                p.terminate()
                try:
                    p.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    p.kill()
                    p.wait()
    verify_native_markers(log.read_text(), "system-close")
    # A press alone is not a successful close if shutdown or worker reaping failed.
    action_log.write_text(action.stdout, encoding="utf-8")


if __name__ == "__main__":
    EVIDENCE.mkdir(exist_ok=True)
    if sys.argv[1:] == ["headless"]:
        headless()
    elif sys.argv[1:] == ["native"]:
        native()
    elif sys.argv[1:] == ["native-system-close"]:
        native_system_close()
    else:
        raise SystemExit("usage: verify.py headless|native|native-system-close")
