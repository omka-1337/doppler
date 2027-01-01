"""The buttons of a plugin source work whatever the source is called.

    python -m unittest discover tests

Runs the dashboard's own JavaScript, so it needs Node.js and is skipped without it.
"""

import json
import shutil
import subprocess
import unittest
from html.parser import HTMLParser
from pathlib import Path

STATIC = Path(__file__).resolve().parents[1] / "web" / "static"
NAMES = ["mine", "Hira's plugins", 'a "quoted" name', "back\\slash", "<b>&amp;", "'); alert(1); ('"]

RENDER = """
const [common, script, names] = JSON.parse(require('fs').readFileSync(0));
const cut = (code, name) => (code.match(new RegExp(`^function ${name}\\\\(.*?^}`, 'ms')) || [''])[0];
const render = new Function([
    ...['escapeHtml', 'jsArg'].map(name => cut(common, name)),
    ...['trustBadge', 'renderSourceRow', 'renderCatalogEntry'].map(name => cut(script, name)),
    'return { renderSourceRow, renderCatalogEntry };',
].join('\\n'))();
console.log(JSON.stringify(names.map(name =>
    render.renderSourceRow({ name, repo: 'a/b', branch: 'main' }, 0)
    + render.renderCatalogEntry({ id: 'tickets', source: name })
    + render.renderCatalogEntry({ id: 'tickets', source: name, installed: true }))));
"""

# Presses each button: what does its handler call, and with which name?
PRESS = """
const handlers = JSON.parse(require('fs').readFileSync(0));
console.log(JSON.stringify(handlers.map(code => {
    let called;
    const spy = name => (...args) => { called = [name, args[0]]; };
    new Function('setSourceTrust', 'removePluginSource', 'installPlugin', 'uninstallPlugin', code)(
        spy('trust'), spy('remove'), spy('install'), spy('uninstall'));
    return called;
})));
"""


def node(script: str, data):
    done = subprocess.run(["node", "-e", script], input=json.dumps(data), capture_output=True, text=True, timeout=30)
    if done.returncode:
        raise AssertionError(done.stderr)
    return json.loads(done.stdout)


class Controls(HTMLParser):
    def __init__(self, html: str):
        super().__init__()
        self.found = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if "data-run" in attrs:
            self.found.append(attrs)


@unittest.skipUnless(shutil.which("node"), "needs Node.js")
class SourceButtonsTest(unittest.TestCase):
    def test_any_name(self):
        code = [(STATIC / name).read_text(encoding="utf-8") for name in ("common.js", "script.js")]
        for name, html in zip(NAMES, node(RENDER, [*code, NAMES])):
            with self.subTest(name=name):
                controls = Controls(html).found
                self.assertEqual(
                    node(PRESS, [c.get("onclick") or c.get("onchange") for c in controls]),
                    [["trust", name], ["remove", name], ["install", name], ["install", name], ["uninstall", "tickets"]],
                )
                self.assertEqual([c["data-run"] for c in controls[:2]], [f"source:{name}"] * 2)
                self.assertEqual(controls[2]["data-act"], f"install:{name}")


if __name__ == "__main__":
    unittest.main()
