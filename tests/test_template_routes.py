import unittest
from pathlib import Path

from flask import url_for
from jinja2 import nodes

from app import app


class TemplateRouteTests(unittest.TestCase):
    def test_all_templates_parse_and_reference_real_endpoints(self):
        template_dir = Path(__file__).resolve().parents[1] / "templates"
        failures = []

        with app.test_request_context("/"):
            for template_path in sorted(template_dir.glob("*.html")):
                source = template_path.read_text(encoding="utf-8")
                try:
                    parsed = app.jinja_env.parse(source)
                except Exception as exc:
                    failures.append(f"{template_path.name}: template syntax error: {exc}")
                    continue

                for call in parsed.find_all(nodes.Call):
                    if not isinstance(call.node, nodes.Name) or call.node.name != "url_for":
                        continue
                    if not call.args or not isinstance(call.args[0], nodes.Const):
                        continue
                    endpoint = call.args[0].value
                    if endpoint not in app.view_functions:
                        failures.append(f"{template_path.name}: unknown url_for endpoint {endpoint!r}")

        self.assertEqual([], failures, "\\n".join(failures))


if __name__ == "__main__":
    unittest.main()
