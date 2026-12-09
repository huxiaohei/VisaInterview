.PHONY: install db migrate migration dev worker test lint format api-types

# 第一次使用：make install && make dev
install:
	cd backend && uv sync
	cd frontend && npm install

db:
	docker compose up -d --wait db

migrate: db
	cd backend && uv run alembic upgrade head

# 生成迁移：make migration m="<模块>_<英文描述>"，例如 make migration m="cases_add_priority"
migration: migrate
	cd backend && uv run alembic revision --autogenerate -m "$(m)"
	cd backend && uv run ruff format -q migrations/versions && uv run ruff check --fix -q migrations/versions

# 数据库 + 后端 :8000 + 后台任务进程 + 前端 :5173，Ctrl-C 一起停。浏览器开 http://localhost:5173
dev: migrate
	@trap 'kill 0' INT TERM EXIT; \
	(cd backend && uv run uvicorn app.main:create_app --factory --reload --reload-dir app --port 8000) & \
	(cd backend && uv run watchfiles --filter python "python -m app.worker" app) & \
	(cd frontend && npm run dev) & \
	wait

worker: db
	cd backend && uv run python -m app.worker

test: db
	cd backend && uv run pytest
	cd frontend && npm test

lint:
	cd backend && uv run ruff check . && uv run ruff format --check .
	cd frontend && npm run lint

format:
	cd backend && uv run ruff check --fix . && uv run ruff format .

# 改了后端接口后运行：从接口定义重新生成 frontend/src/api/schema.d.ts（不需要启动服务）
api-types:
	cd backend && uv run python -m app.cli export-openapi var/openapi.json
	cd frontend && npx --yes -p typescript@5 -p openapi-typescript@7 openapi-typescript ../backend/var/openapi.json -o src/api/schema.d.ts
