# SPDX-License-Identifier: MIT
# `make help` lists the commands. Example: make test CXX=clang++

CXX ?= c++

.DEFAULT_GOAL := help
.PHONY: help submodules test test-pragmas test-reading test-designs test-forms test-prepare test-cores test-tasks test-sycl test-library lint format

help: ## Show this list
	@awk -F ':.*## ' '/^[a-z-]+:.*## / {printf "  make %-13s %s\n", $$1, $$2}' Makefile

submodules: ## Fetch the submodules
	git submodule update --init

test: test-pragmas test-reading test-designs test-prepare test-cores test-tasks test-sycl test-forms ## Run the tests; needs python3-clang. Faster with -j2

test-pragmas:
	python3 tests/test_pragmas.py

test-reading:
	python3 tests/test_convert.py $(CXX) Parsing Notes Reading

test-designs:
	python3 tests/test_convert.py $(CXX) Designs

test-prepare: ## Pragmas that depend on macros and template arguments
	python3 tests/test_prepare.py $(CXX)

test-tasks: ## hls::task, split and merge, streams of blocks, burst_maxi
	python3 tests/test_tasks.py $(CXX)

test-cores: ## FIR, FFT, DSP intrinsics and --library
	python3 tests/test_cores.py $(CXX)

test-sycl: ## Forms of SYCL that need rewriting before they can be read
	python3 tests/test_sycl.py $(CXX)

test-forms: ## Every form of HLS code into every other; about 5 minutes on 12 cores
	python3 tests/test_forms.py $(CXX)

test-library: ## Test with a library in Vitis HLS; HLSBRIDGE_LIBRARY is its folder
	python3 tests/test_library.py $(CXX)

lint: ## Format and lint checks, as in CI
	tools/lint.sh

format: ## Format the C++ code, then lint
	tools/lint.sh --fix
