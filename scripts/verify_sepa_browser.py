"""Check the staged SEPA browser view using the runner's Chrome and ChromeDriver."""

import functools
import hashlib
import http.server
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.request import ProxyHandler, Request, build_opener


LOOPBACK = build_opener(ProxyHandler({}))


class QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *_):
        pass


@contextmanager
def serving(directory):
    handler = functools.partial(QuietHandler, directory=directory)
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            thread.join()


def driver_command(origin, method, path, payload=None):
    request = Request(
        origin + path, method=method, headers={"Content-Type": "application/json"},
        data=json.dumps(payload).encode() if payload is not None else None,
    )
    with LOOPBACK.open(request, timeout=30) as response:
        return json.load(response)["value"]


@contextmanager
def chrome():
    executable = shutil.which("chromedriver")
    if not executable and "CHROMEWEBDRIVER" in os.environ:
        executable = str(Path(os.environ["CHROMEWEBDRIVER"]) / "chromedriver")
    if not executable:
        raise RuntimeError("The hosted browser check requires the runner's ChromeDriver")
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "driver.log"
        with path.open("wb") as log:
            process = subprocess.Popen([executable, "--port=0"], stdout=log, stderr=subprocess.STDOUT)
            try:
                started = None
                for _ in range(100):
                    started = re.search(r"started successfully on port ([1-9][0-9]*)", path.read_text(errors="replace"))
                    if started or process.poll() is not None:
                        break
                    time.sleep(0.1)
                if not started:
                    raise RuntimeError("ChromeDriver did not start on a loopback port")
                origin = "http://127.0.0.1:" + started.group(1)
                session = driver_command(origin, "POST", "/session", {
                    "capabilities": {"alwaysMatch": {
                        "browserName": "chrome",
                        "goog:chromeOptions": {"args": ["--headless", "--disable-dev-shm-usage"]},
                        "timeouts": {"script": 15000, "pageLoad": 15000},
                    }},
                })
                prefix = "/session/" + session["sessionId"]

                def command(method, endpoint, payload=None):
                    return driver_command(origin, method, prefix + endpoint, payload)

                try:
                    yield command, session["capabilities"]["browserVersion"]
                finally:
                    command("DELETE", "")
            finally:
                process.terminate()
                process.wait(timeout=10)


def verify_page(command, directory, expected_status):
    json_path = directory / "data/sepa-planning.json"
    csv_path = directory / "data/sepa-planning.csv"
    snapshot = json.loads(json_path.read_text(encoding="utf-8"))
    notices = snapshot["notices"]
    health = snapshot["source_health"]
    expected_case_count = len({case for row in notices for case in row["local_case_ids"]})
    expected_ids = [row["document_id"] for row in notices]
    with serving(directory) as origin:
        command("POST", "/url", {"url": origin + "/planning.html"})
        view = command("POST", "/execute/async", {"args": [], "script": """
            const done = arguments[arguments.length - 1];
            const byId = id => document.getElementById(id);
            const ids = () => [...document.querySelectorAll('#notice-rows tr')].map(row => row.dataset.documentId);
            const contents = id => byId(id).textContent;
            const hash = async path => {
              const response = await fetch(path);
              if (!response.ok) throw new Error('Export request failed');
              const bytes = await crypto.subtle.digest('SHA-256', await response.arrayBuffer());
              return Array.from(new Uint8Array(bytes), byte => byte.toString(16).padStart(2, '0')).join('');
            };
            async function check() {
              if (byId('milestones').hidden) {
                if (contents('source-status').includes('could not be loaded')) done({error: 'Snapshot error'});
                else setTimeout(check, 50);
                return;
              }
              const allIds = ids();
              const reviewed = [...document.querySelectorAll('.reviewed-evidence')].map(details => ({
                id: details.closest('tr').dataset.documentId,
                text: details.textContent,
                links: [...details.querySelectorAll('a')].map(link => link.href)
              }));
              const kind = byId('event-kind');
              kind.value = 'environmental_determination';
              kind.dispatchEvent(new Event('change'));
              const filtered = ids();
              const links = [...document.querySelectorAll('.exports a')].map(link => link.getAttribute('href'));
              try {
                done({
                  ids: allIds, filtered, reviewed, links, hashes: await Promise.all(links.map(hash)),
                  status: contents('source-status'), documentCount: contents('document-count').replaceAll(',', ''),
                  caseCount: contents('case-count').replaceAll(',', ''), latestDocument: contents('latest-document'),
                  latestPublication: contents('latest-publication'),
                  lastAttempt: contents('last-attempt'), lastSuccess: contents('last-success')
                });
              } catch (error) {
                done({error: error.message});
              }
            }
            check();
        """})
    expected_paths = ["data/sepa-planning.csv", "data/sepa-planning.json"]
    expected_hashes = [hashlib.sha256(path.read_bytes()).hexdigest() for path in (csv_path, json_path)]
    if view.get("error"):
        raise RuntimeError(f"Staged browser error: {view['error']}")
    if view["ids"] != expected_ids or view["filtered"] != [
        row["document_id"] for row in notices if row["event_kind"] == "environmental_determination"
    ]:
        raise RuntimeError("Browser milestone order or filtering differs from JSON")
    expected_reviewed = [(row["document_id"], row["reviewed_evidence"])
                         for row in notices if row.get("reviewed_evidence")]
    if len(view["reviewed"]) != len(expected_reviewed):
        raise RuntimeError("Browser attached a different number of reviewed notices")
    for actual, (identity, review) in zip(view["reviewed"], expected_reviewed, strict=True):
        expected_terms = [review["scope_summary"], "Parcel references remain unresolved."]
        expected_terms.extend(party["name"] for party in review["organizations"])
        expected_terms.extend(reference["parcel_text"] for reference in review["parcel_resolution"]["references"]
                              if reference["parcel_text"])
        links = [document["source_url"] for document in review["documents"]]
        if actual["id"] != identity or actual["links"] != links or not all(term in actual["text"] for term in expected_terms):
            raise RuntimeError("Browser omitted or misattributed reviewed planning evidence")
    if view["links"] != expected_paths or view["hashes"] != expected_hashes:
        raise RuntimeError("Browser export links returned different files")
    if (view["documentCount"], view["caseCount"], view["latestDocument"], view["latestPublication"]) != (
        str(len(notices)), str(expected_case_count), health["latest_document_date"], health["latest_publication_date"]
    ):
        raise RuntimeError("Browser counts or freshness dates differ from JSON")
    if view["status"] != expected_status or view["lastAttempt"] == "—" or view["lastSuccess"] == "—":
        raise RuntimeError("Browser status or refresh timestamps were not rendered")
    return {"milestones": len(expected_ids), "csv_sha256": expected_hashes[0], "json_sha256": expected_hashes[1]}


def verify_browser(public, failed_public):
    with chrome() as (command, version):
        fresh = verify_page(command, public, "Latest refresh succeeded.")
        preserved = verify_page(command, failed_public, "Latest refresh failed. Showing the last retained snapshot.")
    return {"chrome_version": version, "fresh_snapshot": fresh, "failed_snapshot": preserved}
