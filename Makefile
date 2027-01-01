PROBE := build/mem_probe
SRC := wildfire/probes/mem_probe.c
CC ?= cc

.PHONY: build check selftest test clean

build: $(PROBE)

$(PROBE): $(SRC)
	mkdir -p build
	$(CC) -O2 -Wall -Wextra -o $@ $(SRC)

selftest:
	python3 -m wildfire.cli selftest

test: build selftest
	python3 -m unittest discover -s tests -v

check: build selftest test
	python3 -m wildfire.cli check --no-isolation --no-update-check --mem-probe $(PROBE) --probe-mib 16
	python3 -m wildfire.cli stress ram --stress-size 16 --stress-duration 0.2 --no-update-check

clean:
	rm -rf build
