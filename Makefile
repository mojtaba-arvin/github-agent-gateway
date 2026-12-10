.PHONY: test

PYTHON ?= python3

# Run the repository's standard-library Python unit-test suite.
test:
	$(PYTHON) -m unittest discover -s tests -p 'test_*.py' -v
