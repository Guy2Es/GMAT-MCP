# core/spec/schema.py
"""
JSON Schema of the Mission Spec, for the AI agent and the UI.
Regenerate after any model change:  python -m core.spec.schema
"""
import json
import os

from .mission import SPEC_VERSION, Mission

SCHEMA_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "schema.json")


def build_schema() -> dict:
    schema = Mission.model_json_schema()
    return {"$schema": "https://json-schema.org/draft/2020-12/schema",
            "$id": f"https://gmat-mcp/spec/v{SPEC_VERSION}/mission.json", **schema}


def render_schema() -> str:
    return json.dumps(build_schema(), indent=2, ensure_ascii=False) + "\n"


if __name__ == "__main__":
    with open(SCHEMA_PATH, "w", encoding="utf-8", newline="\n") as f:
        f.write(render_schema())
    print(f"Wrote {SCHEMA_PATH}")
