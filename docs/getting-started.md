# Getting started

## Install

```
pip install jevlin
```

The package has no dependencies and needs no `curl` or other binary. It is typed (it ships `py.typed`), so a type checker checks your calls against it.

On macOS, the python.org installers ship Python without trust roots, and the client uses the system's trust roots as Python sees them. Run the "Install Certificates" step once (`Install Certificates.command` in that Python's folder under Applications), or set `SSL_CERT_FILE` to a CA bundle. Without either, every call fails certificate verification (`CERTIFICATE_VERIFY_FAILED`, raised as a `TransportError`).

## Keys

Create a key for a project at https://platform.jevlin.ai.

The supported ways to get a key are `KeySource.from_file`, `KeySource.from_env` and the default of `Client()` (the `JEVLIN_API_KEY` variable). `Client` takes a `Secret`, never a plain `str`: a string key is a `ValueError`. `Client()` with no key reads `JEVLIN_API_KEY` once, when it is built, and its base URL defaults to `https://api.jevlin.ai` (`jevlin.DEFAULT_BASE_URL`); a missing or unusable variable is a `ConfigError`. Another https host needs `allow_custom_base_url=True`.

- `KeySource.from_file(path)`: the file must be a regular file (a symlink is refused), hold the key alone on one line, be at most 4096 bytes plus one trailing `\n` or `\r\n` (as `run_keys.mint` writes it), and be mode 0600 (no group or other bits). It is read as UTF-8, and one leading byte-order mark (as Windows editors write) is dropped. The mode check is skipped on Windows, where mode bits mean nothing: keep the file in a directory only you can read.
- `KeySource.from_env("JEVLIN_API_KEY")`: the name must be a variable name (letters, digits, underscores), and the variable must be set and hold the key alone.

Surrounding whitespace is stripped. What is left must be printable ASCII with no spaces, 1 to 4096 characters: a key with a byte-order mark inside it, a typographic quote or an accented letter is a `ConfigError`. No `ConfigError` names the value, the path or the variable, so a key passed where a path or a name belongs is not shown either.

The key is held only in memory. A response string that holds the active key (16 characters or more) is returned with it replaced by `<redacted>`. `repr`, `str` and `format` of a `Secret` and of a `Client` show `<redacted>`, a `Secret` cannot be pickled or copied, and no error message, log record or debug output holds the key. The transport builds its handlers at debug level 0, so a process-wide `http.client.HTTPConnection.debuglevel = 1` set for some other library never prints a request.

## The first call

```python
from jevlin import Client, KeySource

client = Client(key=KeySource.from_file("jevlin.key"))  # the key alone on one line, in a file of mode 0600
result = client.search("example query")
print(result.request_id)
for candidate in result.candidates:
    print(candidate.provider, candidate.status, len(candidate.citations))
```

Next:

- [Search](search.md): what each parameter accepts, what a result holds, and reading a page with `fetch`.
- [Dated search](dated-search.md): searching the web as it was at a cutoff.
- [Errors and limits](errors-and-limits.md): what a call raises, and how it waits and retries.
