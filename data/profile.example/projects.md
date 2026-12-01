---
title: Projects
type: projects
---
# Projects

## Project: Support Copilot
- **Company:** Fintera
- **Role:** Lead AI Engineer
- **Period:** 2023-06 – 2025-02
- **Stack:** Python, LangChain, FastAPI, PostgreSQL, pgvector, Claude API, OpenAI API, Redis, Docker, AWS
- **Domain:** Customer support

Retrieval-augmented assistant that drafts answers for support agents from 40,000 help-center articles,
policy documents and past tickets. Hybrid retrieval (pgvector + PostgreSQL full-text search, reciprocal rank
fusion), LangChain chains for query rewriting and answer drafting, citations on every answer.

**Achievements**
- Cut average handling time by 32% across 120 support agents within three months of launch.
- Raised answer grounding to 0.96 on a 300-question golden set judged by an LLM-as-judge.
- Lowered LLM cost per answer by 41% with Claude prompt caching and smaller models for query rewriting.

## Project: MCP Tooling Platform
- **Company:** Fintera
- **Role:** Lead AI Engineer
- **Period:** 2024-11 – present
- **Stack:** Python, Model Context Protocol, Claude API, LangChain, FastAPI, Docker, Kubernetes, PostgreSQL
- **Domain:** Customer support

Three internal MCP servers (CRM, ticketing, knowledge base) written with the Python MCP SDK, exposing 14 tools
to Claude-based agents. A multi-agent triage workflow built with LangChain agents classifies incoming tickets,
gathers account context through the MCP tools and proposes a resolution for human approval.

**Achievements**
- 60% of tier-1 tickets are triaged automatically, with a human approving every customer-facing action.
- Tool-call guardrails (schema validation, allow-lists, audit log) passed the company's security review.
- Agent evaluation suite with 150 scripted scenarios runs on every pull request in GitHub Actions.

## Project: Claims Document Pipeline
- **Company:** InsurePoint
- **Role:** Tech Lead
- **Period:** 2020-09 – 2023-02
- **Stack:** Python, Django, Celery, Redis, PostgreSQL, Kafka, Kubernetes, Terraform, AWS
- **Domain:** Insurance

Event-driven pipeline that ingests claim documents, runs OCR and a document classifier, extracts fields and
routes claims to adjusters. Moved from cron jobs on EC2 to Kafka consumers on k8s.

**Achievements**
- Scaled to 2 million documents per month with p95 processing time down from 9 s to 1.2 s.
- Led the migration to Kubernetes (EKS) with Terraform; infrastructure cost fell by 27%.
- Mentored three junior engineers, two of them promoted within a year.

## Project: Pricing API
- **Company:** InsurePoint
- **Role:** Senior Python Engineer
- **Period:** 2019-06 – 2020-08
- **Stack:** Python, FastAPI, PostgreSQL, Docker, GitHub Actions
- **Domain:** Insurance

REST API that prices insurance products for partner insurers, with versioned pricing rules.

**Achievements**
- 99.95% uptime over 18 months at 300 requests per second peak.

## Project: pg-eval (open source)
- **Company:** Personal
- **Role:** Author and maintainer
- **Period:** 2024-01 – present
- **Stack:** Python, PostgreSQL, pgvector, pytest
- **Domain:** Developer tools

A small Python package that evaluates retrieval quality (recall@k, MRR) of pgvector-based search inside pytest.

**Achievements**
- 300 GitHub stars; used by two companies in their CI pipelines.
