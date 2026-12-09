"""Builds static/data.json for hosted mode (GitHub Pages). Run by the scheduled workflow."""
import json, os
import aggregator

data = aggregator.build()
out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "data.json")
with open(out, "w") as f:
    json.dump({"building": False, "error": None, "data": data}, f)
print(f"wrote {out}: {len(data['stories'])} stories")
