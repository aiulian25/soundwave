.PHONY: help build up down logs shell migrate frontend backend clean scan security-scan

help:
	@echo "SoundWave - Available Commands"
	@echo "================================"
	@echo "make build     - Build Docker images"
	@echo "make up        - Start all services"
	@echo "make down      - Stop all services"
	@echo "make logs      - View logs"
	@echo "make shell     - Open Django shell"
	@echo "make migrate   - Run database migrations"
	@echo "make frontend  - Install frontend dependencies"
	@echo "make backend   - Install backend dependencies"
	@echo "make clean     - Remove containers, keeping all data"
	@echo "make scan          - Image and Dockerfile checks (trivy, grype and hadolint must all be installed and pass)"
	@echo "make security-scan - Full security suite (code, deps, config, secrets, SBOM, image)"

build:
	docker compose build

up:
	docker compose up -d
	@echo "SoundWave is starting..."
	@echo "Access at: http://localhost:8889"

down:
	docker compose down

logs:
	docker compose logs -f soundwave

shell:
	docker compose exec soundwave python manage.py shell

migrate:
	docker compose exec soundwave python manage.py migrate

frontend:
	cd frontend && npm install

backend:
	cd backend && pip install -r requirements.txt

clean:
	docker compose down
	@echo "Containers removed. Your database and audio are untouched."

scan: export IMAGE_TAG ?= soundwave:latest
scan:
	@echo "=== Scanning Docker image and Dockerfile ==="
	@failed=0; summary='Scan summary'; \
	run_scan_check() { \
		tool=$$1; url=$$2; shift 2; \
		if ! command -v "$$tool" >/dev/null 2>&1; then \
			printf '%s is required. Install it from %s\n' "$$tool" "$$url" >&2; \
			result=missing; failed=1; \
		elif "$$tool" "$$@"; then \
			result=passed; \
		else \
			result="failed (exit $$?)"; failed=1; \
		fi; \
		summary="$$summary | $$tool=$$result"; \
	}; \
	run_scan_check trivy https://aquasecurity.github.io/trivy image --exit-code 1 --severity HIGH,CRITICAL "$$IMAGE_TAG"; \
	run_scan_check grype https://github.com/anchore/grype "$$IMAGE_TAG" --fail-on high; \
	run_scan_check hadolint https://github.com/hadolint/hadolint Dockerfile; \
	printf '%s\n' "$$summary"; \
	exit "$$failed"

# Full security suite — mirrors SECURITY_ASSESSMENT.md §8 and the CI security-scan workflow.
# Reports are written to ./security-reports (gitignored). Pass ARGS for options, e.g.
#   make security-scan ARGS="--report-only"   or   make security-scan ARGS="--no-image"
security-scan:
	@bash scripts/security-scan.sh $(ARGS)
