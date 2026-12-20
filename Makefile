.PHONY: test dry-run validate-manifest

test:
	python -m pytest -q

dry-run:
	PYTHONPATH=src python -m g3pp_benchmark.cli dry-run --config config/benchmark.yaml

validate-manifest:
	PYTHONPATH=src python -m g3pp_benchmark.cli validate-manifest --manifest data/input/source_manifest.csv
