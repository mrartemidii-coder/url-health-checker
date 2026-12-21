# URL Health Checker

A small, dependency-free Python CLI that checks whether URLs are reachable and reports their HTTP status codes.

## Features

- Check one or many URLs
- Configurable HTTP method and timeout
- Optional custom User-Agent
- JSON output for scripts and CI
- Exit status `0` when every URL is healthy, `1` when a check fails

## Usage

```bash
python3 urlcheck.py https://github.com https://example.com
```

```text
OK      200     https://github.com      0.18s
OK      200     https://example.com     0.10s
```

Use JSON output:

```bash
python3 urlcheck.py --json https://example.com
```

Add a timeout or User-Agent:

```bash
python3 urlcheck.py --timeout 5 --user-agent "my-monitor/1.0" https://example.com
```

Available options:

```text
--method {GET,HEAD}  HTTP method (default: HEAD)
--timeout SECONDS    Request timeout (default: 10)
--json               Emit JSON
--user-agent TEXT    Custom User-Agent header
--quiet              Suppress successful text output
```

## Tests

```bash
python3 -m unittest -v test_urlcheck.py
```

## License

MIT
