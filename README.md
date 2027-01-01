# Wildfire 5

One Linux application for system diagnostics, desktop health checks, the
digitiser SQLite record store, the host/fleet diagnostics agent and
7-Zip data packing — the four AARPOTECH programs in one: Wildfire,
Diag-Agent, digidata and data7z, merged at Rick's order (Dec 31, 2026).
Every maker's name stays on their work.

## Layout

- `wildfire/cli.py` - single `wildfire` entry point with `check`, `stress`,
  `agent`, `fleet`, `data`, `data7z`, `update`, `support` and `selftest` commands
- `wildfire/checks/` - passive system probes: `cpu`, `memory`, `storage`, `services`,
  `drivers` (every device under `/sys/bus/*/devices` with an unbound or missing
  kernel driver, matched against `/lib/modules/<release>/modules.alias`)
- `wildfire/desktop_checks.py` - desktop probes: `cpu_desktop`, `memory_psi`,
  `gpu_drm`, `storage_desktop`, `desktop_audio`, `mem_probe`
- `wildfire/runner.py` - check registry, per-check subprocess isolation, timeouts
  and the run lockfile
- `wildfire/config.py` - TOML thresholds (`~/.config/wildfire/desktop.toml`)
- `wildfire/schema.py` - normalized `CheckResult`, severities and exit codes
- `wildfire/stress.py` - active RAM pattern-fill/verify stress test
- `wildfire/store.py` - SQLite digitiser record store (merged from Digidata)
- `wildfire/agent.py` - host diagnostics agent and report
- `wildfire/bundles.py` - CRIT diagnostic bundle collector
- `wildfire/fleet.py` - SSH fleet poller
- `wildfire/pack7z.py` - data7z, merged in: pack and verify data directories
  with 7-Zip (LZMA2), SHA-256 manifest and receipt, as `wildfire data7z`
- `wildfire/update.py` - update checks, release install and post-install rebuild
- `wildfire/probes/mem_probe.c` - bounded memory verify/latency/throughput probe
- `desktop.toml.example` - sample config with default thresholds
- `tests/` - fixture-based unit tests

## Usage

```sh
python3 -m wildfire.cli selftest
python3 -m wildfire.cli check [--json] [--check NAME ...] [--config FILE]
python3 -m wildfire.cli check --mem-probe build/mem_probe --probe-mib 64
python3 -m wildfire.cli stress ram --stress-size 128 --stress-duration 2
python3 -m wildfire.cli agent [--no-bundle] [--bundle-dir DIR]
python3 -m wildfire.cli fleet [--node diag@10.20.0.1]
python3 -m wildfire.cli data [--db FILE] [--tail 5] [--append SOURCE CHANNEL JSON]
python3 -m wildfire.cli data7z pack DIR [-o ARCHIVE.7z] | data7z verify ARCHIVE.7z [--deep]
python3 -m wildfire.cli update [--check]
python3 -m wildfire.cli support
make build                 # compile wildfire/probes/mem_probe.c into build/mem_probe
make test                  # build probe + selftest + unit tests
make check                 # build, selftest, tests, then live check and stress run
```

Legacy flag forms such as `--selftest`, `--json --check memory`,
`--stress ram --stress-size 16` and `--update` are accepted as well.

Exit codes: `0` OK, `1` WARN, `2` CRIT / config error, `3` lock held,
`4` update install failed.

Agent bundle collection triggers on `CRIT`, enforces a cooldown and free-space
guard, and prunes old bundles. The agent kill switch is `/etc/wildfire.disable`
(override with `WILDFIRE_KILL_SWITCH`); fleet nodes come from `WILDFIRE_NODES`
or `--node`.

## Updates and rebuilds

On startup (unless `--no-update-check` or `WILDFIRE_NO_UPDATE_CHECK=1`) the
CLI rebuilds stale, missing or broken local helpers and checks
`WILDFIRE_UPDATE_URL` (default `update.json` on the Wildfire-5 repository) for a
newer release, printing the release link. `wildfire update` installs the
release with pip and then forces a helper rebuild (`rebuild_on_startup(force=True)`)
so the compiled memory probe is refreshed after every update. The probe source
is shipped inside the package (`wildfire/probes/mem_probe.c`) so an installed
wheel can rebuild it, and `setup.py` compiles the probe during install when a C
compiler is present.

Manifest format:

```json
{"version": "1.1.0", "url": "https://.../wildfire-1.1.0.tar.gz", "notes": "..."}
```

## Build

No local shell is required: `.github/workflows/ci.yml` compiles the probe, runs
the selftest and unit tests on ubuntu-latest, smoke-runs the commands and builds
a wheel. `Makefile` provides the same targets locally.
