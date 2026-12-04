.DEFAULT_GOAL := help

MYSQL = docker compose exec -T mysql sh -c 'MYSQL_PWD="$$MYSQL_PASSWORD" mysql -u"$$MYSQL_USER" "$$MYSQL_DATABASE"'
PY    = uv run python
EVAL  = $(PY) -m sectra.evaluation.retrieval_eval

.PHONY: help install up down all download db db-schema db-load db-derive sections chunks embed index test eval threshold db-role sql-eval routing-eval api up-api down-api docker-build build logs deploy-data frontend

help:
	@echo "make install    create .venv (Python 3.14) and install dependencies from uv.lock"
	@echo "make up         start MySQL and Qdrant"
	@echo "make all        full offline pipeline: download -> db -> sections -> chunks -> embed -> index"
	@echo "make test       unit tests (no network)"
	@echo "make eval       retrieval evaluation, both question sets (needs Qdrant + API keys)"
	@echo "make threshold  refusal-threshold sweep from the saved eval results"
	@echo "make down       stop the containers"
	@echo "make api        run FastAPI backend service"
	@echo "make frontend   run Vite React frontend development server"

install:
	uv sync

up:
	docker compose up -d

down:
	docker compose --profile api down

build:
	docker compose --profile api build

logs:
	docker compose --profile api logs -f --tail 50 api

deploy-data:
	scripts/deploy_data.sh $(HOST)

api:
	uv run uvicorn sectra.api.main:app --reload

docker-build:
	docker build -t sectra-api .

up-api:
	docker compose --profile api up -d --build

down-api:
	docker compose --profile api stop api

all: download db sections chunks embed index

download:
	$(PY) -m sectra.ingestion.download
	$(PY) -m sectra.ingestion.dataset_report

db-schema:
	$(MYSQL) < sql/schema.sql

db-load:
	$(PY) -m sectra.ingestion.load_manifests
	$(PY) -m sectra.ingestion.xbrl_loader
	$(PY) -m sectra.ingestion.load_metric_map

db-derive:
	$(MYSQL) < sql/views.sql
	$(MYSQL) < sql/post_load.sql

db-role:
	$(PY) -m sectra.storage.setup_reader

db: db-schema db-load db-derive db-role

sections:
	$(PY) -m sectra.parsing.build_sections

chunks:
	$(PY) -m sectra.ingestion.chunker

embed:
	$(PY) -m sectra.ingestion.embed_chunks

index:
	$(PY) -m sectra.ingestion.index_chunks

test:
	uv run pytest -q

eval:
	for s in original paraphrased; do \
		for v in dense rerank; do $(EVAL) --variant $$v --set $$s || exit 1; done; \
		$(EVAL) --compare dense rerank --set $$s; \
	done

threshold:
	$(PY) -m sectra.evaluation.threshold --variant rerank
	$(PY) -m sectra.evaluation.threshold --variant dense

sql-eval:
	$(PY) -m sectra.evaluation.sql_eval

routing-eval:
	$(PY) -m sectra.evaluation.routing_eval --retrieval --end-to-end

frontend:
	cd frontend && npm run dev
