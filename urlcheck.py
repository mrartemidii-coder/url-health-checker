#!/usr/bin/env python3
"""Check the availability of one or more HTTP(S) URLs."""

import argparse
import json
import sys
import time
import urllib.error
import urllib.request


def check_url(url: str, timeout: float = 10.0, method: str = "HEAD",
              user_agent: str = "url-health-checker/1.0"):
    """Return a dict describing a URL health check."""
    if not url.startswith(("http://", "https://")):
        url = "https://" + url

    request = urllib.request.Request(url, method=method)
    request.add_header("User-Agent", user_agent)
    start = time.monotonic()

    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status = response.status
            elapsed = time.monotonic() - start
            healthy = 200 <= status < 400
            return {
                "url": url,
                "status": status,
                "ok": healthy,
                "elapsed_seconds": round(elapsed, 3),
                "error": None,
            }
    except urllib.error.HTTPError as exc:
        elapsed = time.monotonic() - start
        return {
            "url": url,
            "status": exc.code,
            "ok": False,
            "elapsed_seconds": round(elapsed, 3),
            "error": None,
        }
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        elapsed = time.monotonic() - start
        reason = getattr(exc, "reason", exc)
        return {
            "url": url,
            "status": None,
            "ok": False,
            "elapsed_seconds": round(elapsed, 3),
            "error": str(reason),
        }


def build_parser():
    parser = argparse.ArgumentParser(
        description="Check whether one or more HTTP(S) URLs are healthy."
    )
    parser.add_argument("urls", nargs="+", help="URL or URLs to check")
    parser.add_argument("--method", choices=("GET", "HEAD"), default="HEAD")
    parser.add_argument("--timeout", type=float, default=10.0,
                        help="request timeout in seconds (default: 10)")
    parser.add_argument("--json", action="store_true", help="emit JSON output")
    parser.add_argument("--quiet", action="store_true",
                        help="suppress successful text output")
    parser.add_argument("--user-agent", default="url-health-checker/1.0",
                        help="custom User-Agent header")
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    results = [
        check_url(url, args.timeout, args.method, args.user_agent)
        for url in args.urls
    ]

    if args.json:
        print(json.dumps(results, ensure_ascii=False, indent=2))
    else:
        for result in results:
            if args.quiet and result["ok"]:
                continue
            state = "OK" if result["ok"] else "FAIL"
            status = str(result["status"]) if result["status"] is not None else "ERR"
            detail = f"  {result['error']}" if result["error"] else ""
            print(f"{state:<4} {status:<4} {result['url']:<35} "
                  f"{result['elapsed_seconds']:.2f}s{detail}")

    return 0 if all(result["ok"] for result in results) else 1


if __name__ == "__main__":
    sys.exit(main())
