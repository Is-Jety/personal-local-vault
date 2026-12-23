"""Summarize made-up conversations with the installed local model and check the drafts.

Uses its own private root and never opens the owner's archive. Start the loopback
runtime and load the model with a 32,768-token context first.
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from pkv import drafts
from pkv.config import load_config
from pkv.index.search import refresh
from pkv.ingest.archive import Archive
from pkv.layout import initialize
from pkv.providers.inference import LocalHTTPProvider
from pkv.summaries.write import run, select
from pkv.vault.service import Vault

H, A = "human", "assistant"
CASES = {
    "Untitled chat 14": ("2026-03-02", [
        (H, "I'm building a watering controller for my greenhouse, I call it Mossgate. It's 3 by 5 meters with tomatoes on the left and "
            "ferns on the right. I want it to water by itself while I'm away, up to 12 days. It has to run from the 12 volt battery in the shed, no mains."),
        (A, "An ESP32 suits this. It sleeps at around 10 microamps, wakes on a timer, and can switch 12 volt solenoid valves through MOSFETs. "
            "I suggest capacitive soil sensors, because resistive ones corrode within months. For 12 days unattended, log every reading so you can see what happened."),
        (H, "I tried a resistive sensor last year and it was green after six weeks, so yes. I've decided on the ESP32. How many zones do I need?"),
        (A, "Two zones, because ferns want constant moisture and tomatoes prefer to dry slightly. Place two sensors per zone and average them, "
            "ignoring a sensor that reads outside 5 to 95 percent. Start tomatoes at 35 percent and ferns at 60 percent."),
        (H, "Two zones then. What happens if a valve sticks open? The tank only holds 200 liters."),
        (A, "Add a flow meter after the tank. If flow continues 10 seconds after closing, cut the pump relay and raise an alarm. Also cap each watering at 4 minutes. "
            "At 6 liters a minute that is 24 liters, so a single failure cannot drain the tank."),
        (H, "Good. The 4 minute cap must be in hardware too if possible, I don't trust my own code. My wifi password is Bramble-Fox-99 if you need it for the sketch. "
            "I haven't decided whether to send alerts by text message or just light a red lamp."),
        (A, "A 555 timer on the pump relay gives you a hardware cap. Leave the password out of the sketch and store it in the ESP32's flash with a setup page."),
    ]),
    "quick q": ("2026-04-18", [
        (H, "Mossgate update: the ferns are getting soaked. The controller waters them every 40 minutes even though the soil is wet."),
        (A, "Which sensor values do you see in the log when it triggers?"),
        (H, "Sensor F1 says 61, F2 says 12. F2 is the one near the door."),
        (A, "The average is 36.5, which is below the 60 percent threshold, so it waters. F2 is inside the 5 to 95 range, so your filter does not reject it. "
            "F2 may have lost contact with the soil. Compare the two sensors, and if they differ by more than 25 points, trust the wetter one and flag a fault."),
        (H, "Pushed F2 deeper and it went to 58, so it was an air gap. I'll add the 25 point rule anyway. The battery also dropped from 12.6 to 11.8 volts in 9 days."),
        (A, "That is about 70 percent used on a small lead acid battery. The ESP32 is probably not sleeping, since the wifi radio draws 80 to 160 milliamps while connected. "
            "Connect once a day to upload the log and sleep otherwise. A 10 watt solar panel would also cover the valves."),
        (H, "I'm not buying a solar panel, the shed is in shade all day. Once a day upload is fine. For alerts I've chosen the red lamp, no text messages."),
    ]),
    "Violin": ("2026-04-20", [
        (H, "The E string on my violin whistles when I cross from the A string. Strings are three weeks old."),
        (A, "A whistling E usually comes from the bow touching at a shallow angle, or from a plain steel string. Try a wound E string, and check the bridge has not leaned toward the fingerboard."),
        (H, "The bridge was leaning about 2 mm. Straightened it and it's better but not gone. I'll try a wound E next month."),
    ]),
    "hello": ("2026-04-21", [(H, "hi"), (A, "Hello! How can I help?"), (H, "nothing, just testing")]),
}


def export(name, date, turns):
    stamp = date + "T10:00:00Z"
    return {"uuid": "made-up-" + name, "name": name, "created_at": stamp, "updated_at": stamp, "chat_messages": [
        {"uuid": f"{name}-{index}", "sender": sender, "created_at": stamp, "text": text, "content": [{"type": "text", "text": text}]}
        for index, (sender, text) in enumerate(turns)
    ]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True, help="A new folder for the made-up vault")
    parser.add_argument("--model", required=True)
    parser.add_argument("--model-file", type=Path, required=True)
    parser.add_argument("--context", type=int, default=32768)
    args = parser.parse_args()
    if args.root.exists():
        parser.error("Choose a folder that does not exist yet.")
    initialize(args.root)
    config = load_config(None, args.root)
    source = args.root / "inbox" / "export.json"
    source.write_text(json.dumps([export(name, date, turns) for name, (date, turns) in CASES.items()]), encoding="utf-8")
    Archive(config).add(source, "claude", "made-up")
    vault = Vault(config)
    refresh(vault)
    provider = LocalHTTPProvider(port=1234, model=args.model, artifact=args.model_file, context=args.context,
                                 quantization="unspecified", license_name="unspecified", runtime="unspecified")
    chosen = select(vault, provider="claude", account="made-up", source_ids=[], max_sources=5)
    print(json.dumps(run(config, chosen, provider)))
    texts = {path.name: path.read_text(encoding="utf-8") for path in drafts.folder(config).glob("*.md")}
    everything = "\n".join(texts.values()).replace("-", " ")
    checks = {
        "three drafts, none for small talk": len(texts) == 3,
        "password removed": "Bramble" not in everything,
        "key details kept": all(item in everything for item in ("ESP32", "200 liter", "25", "11.8", "2 mm", "12 day")),
        "one topic per project": not any(name.count("Mossgate") > 1 for name in texts),
        "speaks to the reader": "the owner" not in everything.casefold(),
        "specific titles": not any(word in name.casefold() for name in texts for word in ("untitled", "quick q", "discussion", "clarification")),
    }
    for name, passed in checks.items():
        print("ok  " if passed else "FAIL", name)
    for name, text in texts.items():
        print(f"{len(text):6} characters  {name}")
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
