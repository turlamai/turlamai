#!/usr/bin/env python3
"""Probe official product CNAME hostnames from a GitHub Actions runner.

Reports HTTP status, HTML title and exact source-byte agreement. This is
reachability/deployment evidence, not a real-browser or application test.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from html.parser import HTMLParser
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError
import hashlib
import json
import re
import sys

from scripts.audit_product_docs import github_get


class TitleParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.in_title = False
        self.title = ""

    def handle_starttag(self, tag, attrs):
        if tag == "title":
            self.in_title = True

    def handle_endtag(self, tag):
        if tag == "title":
            self.in_title = False

    def handle_data(self, data):
        if self.in_title:
            self.title += data


def parse_title(text):
    parser = TitleParser()
    parser.feed(text)
    return " ".join(parser.title.split())


def compare_source_and_live(source, live):
    """Check shared HTML identity and byte agreement without browser claims."""
    source_title = parse_title(source)
    live_title = parse_title(live)
    exact = source.replace("\r\n", "\n") == live.replace("\r\n", "\n")
    return source_title, live_title, exact


class MarkupTokens(HTMLParser):
    """Lexical comparison only; not a browser DOM or rendering equivalence test."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tokens = []

    def handle_starttag(self, tag, attrs):
        self.tokens.append(("start", tag, tuple(attrs)))

    def handle_startendtag(self, tag, attrs):
        self.tokens.append(("empty", tag, tuple(attrs)))

    def handle_endtag(self, tag):
        self.tokens.append(("end", tag))

    def handle_data(self, data):
        # Keep whitespace, scripts, styles and visible text intact.
        self.tokens.append(("data", data))

    def handle_comment(self, data):
        self.tokens.append(("comment", data))

    def handle_decl(self, decl):
        self.tokens.append(("decl", decl))

    def handle_pi(self, data):
        self.tokens.append(("pi", data))

    def unknown_decl(self, data):
        self.tokens.append(("unknown-decl", data))


def markup_tokens(html):
    parser = MarkupTokens()
    parser.feed(html.replace("\r\n", "\n"))
    parser.close()
    return parser.tokens


def classify_html_difference(source, live):
    if source.replace("\r\n", "\n") == live.replace("\r\n", "\n"):
        return "exact-normalized"
    if markup_tokens(source) == markup_tokens(live):
        return "same-parser-tokens"
    return "different-parser-tokens"


def html_drift_details(source, live):
    """Report token categories without dumping page content into CI logs."""
    from collections import Counter
    from difflib import SequenceMatcher
    left, right = markup_tokens(source), markup_tokens(live)
    counts = Counter()
    for tag, i, j, k, l in SequenceMatcher(None, left, right, autojunk=True).get_opcodes():
        if tag == "equal":
            continue
        for token in left[i:j]:
            counts["source-" + token[0]] += 1
            if token[0] in ("start", "end", "empty"):
                counts["source-tag:" + token[1]] += 1
        for token in right[k:l]:
            counts["live-" + token[0]] += 1
            if token[0] in ("start", "end", "empty"):
                counts["live-tag:" + token[1]] += 1
    return dict(sorted(counts.items()))


def probe_service(spec):
    repo = spec["repo"]
    domain = spec["domain"]
    if not re.fullmatch(r"[a-z0-9.-]+\.jrtx\.site", domain):
        return repo, None, "invalid service domain"
    base = "https://" + domain
    try:
        def get(path):
            request = Request(base + path, headers={"User-Agent": "turlamai-product-qa/1.0"})
            with urlopen(request, timeout=15) as response:
                if response.geturl() != base + path:
                    raise ValueError("unexpected redirect: " + response.geturl())
                return response.status, response.headers.get_content_type(), response.read(2_000_000).decode("utf-8")
        status, mime, body = get("/")
        if status != 200 or mime != "text/html" or spec["title_contains"].casefold() not in parse_title(body).casefold():
            return repo, None, "service landing page status, MIME or title mismatch"
        status, mime, body = get(spec["health_path"])
        if status != 200 or body.strip() != "ok":
            return repo, None, "service health response mismatch"
        return repo, {"domain": domain, "status": status, "service_health": True}, None
    except (HTTPError, URLError, TimeoutError, ValueError, UnicodeError) as error:
        return repo, None, f"service deployment could not be checked: {error}"


def probe_site(owner, spec):
    if spec.get("kind") == "service":
        return probe_service(spec)
    repo = spec["repo"]
    path = f'{spec["root"]}/index.html'
    prefix = f"https://raw.githubusercontent.com/{owner}/{repo}/main/"
    try:
        cname = github_get(prefix + f'{spec["root"]}/CNAME').decode("utf-8").strip()
        if not re.fullmatch(r"[a-z0-9.-]+\.jrtx\.site", cname):
            return repo, None, f"invalid or unexpected CNAME: {cname!r}"
        source = github_get(prefix + path).decode("utf-8")
        request = Request("https://" + cname + "/", headers={"User-Agent": "turlamai-product-qa/1.0", "Accept": "text/html"})
        with urlopen(request, timeout=15) as response:
            status = response.status
            mime = response.headers.get_content_type()
            address = response.geturl()
            body = response.read(2_000_000).decode("utf-8", errors="replace")
        source_title, live_title, exact = compare_source_and_live(source, body)
        info = {"domain": cname, "status": status, "source_title": source_title,
                "live_title": live_title, "exact_source_bytes": exact,
                "html_difference": classify_html_difference(source, body),
                "source_sha256": hashlib.sha256(source.encode("utf-8")).hexdigest(),
                "live_sha256": hashlib.sha256(body.encode("utf-8")).hexdigest()}
        if not exact:
            info["drift_details"] = html_drift_details(source, body)
        if status != 200 or mime != "text/html":
            return repo, info, f"unexpected HTTP status or content type: {status} {mime}"
        if not source_title or source_title != live_title:
            return repo, info, "live site title differs from checked-in main HTML title"
        if not address.startswith("https://" + cname + "/"):
            return repo, info, f"unexpected redirect destination: {address}"
        return repo, info, None
    except (HTTPError, URLError, TimeoutError, ValueError, UnicodeError) as error:
        return repo, None, f"deployed site could not be checked: {error}"
    except Exception as error:
        return repo, None, f"source or host check failed: {error}"


def main():
    sites = json.loads(Path("docs/product-sites.json").read_text(encoding="utf-8"))
    checked = []
    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = [pool.submit(probe_site, sites["owner"], spec) for spec in sites["sites"]]
        for future in as_completed(futures):
            checked.append(future.result())
    failures = 0
    drift = 0
    same_tokens = 0
    different_tokens = 0
    for repo, info, problem in sorted(checked):
        if problem:
            failures += 1
            print(f"FAIL {repo}: {problem} — {info}")
        elif info.get("service_health"):
            print(f"PASS {repo}: {info['domain']} landing and health routes verified")
        else:
            drift += not info["exact_source_bytes"]
            same_tokens += info["html_difference"] == "same-parser-tokens"
            different_tokens += info["html_difference"] == "different-parser-tokens"
            print(f"PASS {repo}: {info['domain']} HTTP {info['status']} title matched; exact-source={info['exact_source_bytes']}; difference={info['html_difference']}")
            if not info["exact_source_bytes"]:
                print(f"  source-sha256={info['source_sha256']} live-sha256={info['live_sha256']}")
                print("  changed-token-categories=" + json.dumps(info["drift_details"], sort_keys=True))
    print(f"Checked {len(checked)} deployed sites: {failures} failures; {drift} non-identical HTML bodies for review.")
    print(f"HTML drift: {same_tokens} same parser tokens; {different_tokens} different parser tokens (not rendering equivalence or proof of stale deployment).")
    print("Not tested: CSS visual layout, language switching, dynamic assets, OS-specific installs, updates.")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
