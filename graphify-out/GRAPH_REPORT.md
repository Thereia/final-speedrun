# Graph Report - final-speedrun  (2026-11-16)

## Corpus Check
- cluster-only mode — file stats not available

## Summary
- 875 nodes · 1667 edges · 60 communities (42 shown, 18 thin omitted)
- Extraction: 96% EXTRACTED · 4% INFERRED · 0% AMBIGUOUS · INFERRED: 72 edges (avg confidence: 0.88)
- Token cost: 0 input · 0 output

## Graph Freshness
- Built from commit: `5b802e1b`
- Run `git rev-parse HEAD` and compare to check if the graph is stale.
- Run `graphify update .` after code changes (no API cost).

## Community Hubs (Navigation)
- Community 0
- Community 1
- Community 2
- Community 3
- Community 4
- Community 5
- Community 6
- Community 7
- Community 8
- Community 9
- Community 10
- Community 11
- Community 12
- Community 13
- Community 14
- Community 15
- Community 16
- Community 17
- Community 18
- Community 19
- Community 20
- Community 21
- Community 22
- Community 23
- Community 24
- Community 25
- Community 26
- Community 27
- Community 28
- Community 29
- Community 30
- Community 31
- Community 32
- Community 33
- Community 34
- Community 35
- Community 36
- Community 37
- Community 38
- Community 39
- Community 40
- Community 41
- Community 42
- Community 43
- Community 44
- Community 45
- Community 46
- Community 47
- Community 48
- Community 49
- Community 50
- Community 51
- Community 53
- Community 59

## God Nodes (most connected - your core abstractions)
1. `FakeRedis` - 23 edges
2. `get_redis()` - 19 edges
3. `decode_token()` - 19 edges
4. `compilerOptions` - 18 edges
5. `create_access_token()` - 17 edges
6. `AgentState` - 16 edges
7. `ChatClient` - 16 edges
8. `login()` - 16 edges
9. `_headers()` - 16 edges
10. `hash_password()` - 16 edges

## Surprising Connections (you probably didn't know these)
- `test_exceptions_are_app_exceptions()` --uses--> `PermissionException`  [INFERRED]
  backend/tests/test_infra.py → backend/exceptions.py
- `DocxParser` --uses--> `ParsedDocument`  [INFERRED]
  backend/parsers/docx_parser.py → backend/parsers/base.py
- `DocumentIngestionService` --uses--> `ParsedDocument`  [INFERRED]
  backend/parsers/ingestion.py → backend/parsers/base.py
- `_rate_app()` --uses--> `RateLimitMiddleware`  [INFERRED]
  backend/tests/test_infra.py → backend/middleware/rate_limit.py
- `build()` --calls--> `Document`  [INFERRED]
  backend/tests/make_fixture_doc.py → backend/storage/models.py

## Import Cycles
- None detected.

## Communities (60 total, 18 thin omitted)

### Community 0 - "Community 0"
Cohesion: 0.07
Nodes (31): build_graph(), route_by_path(), analyze_exam_points(), analyze_understanding_gaps(), compose_response(), execute_tools(), extract_knowledge_points(), _llm_json() (+23 more)

### Community 1 - "Community 1"
Cohesion: 0.06
Nodes (17): chat(), ChatRequest, ChatResponse, DocumentItem, DocumentListResponse, _invalidate_list_cache(), list_documents(), search_documents() (+9 more)

### Community 2 - "Community 2"
Cohesion: 0.06
Nodes (18): ChatClient, _make_http_client(), Handler, main(), _Msg, state(), clear(), client() (+10 more)

### Community 3 - "Community 3"
Cohesion: 0.05
Nodes (40): dependencies, axios@^1.7.0, markdown-it@^14.0.0, vue@^3.4.0, @vueuse/core@^10.0.0, devDependencies, jsdom@^31.0.1, @types/markdown-it@^14.0.0 (+32 more)

### Community 4 - "Community 4"
Cohesion: 0.09
Nodes (12): create_chat_client(), create_zhipu_client(), get_chat_client(), get_settings(), Settings, health(), lifespan(), close_db() (+4 more)

### Community 5 - "Community 5"
Cohesion: 0.11
Nodes (15): login(), LoginRequest, RefreshRequest, FakeRedis, FakeUser, _patch(), test_login_rejects_inactive_user(), test_login_rejects_unknown_user_and_counts_failure() (+7 more)

### Community 6 - "Community 6"
Cohesion: 0.08
Nodes (12): _error_app(), _request_id_app(), test_app_exception_envelope(), test_exception_status_and_default_detail(), test_http_exception_envelope_and_headers(), test_request_id_is_unique_per_request(), test_request_id_sets_header_and_state(), test_request_id_writes_structured_access_log() (+4 more)

### Community 7 - "Community 7"
Cohesion: 0.08
Nodes (14): RegisterRequest, seconds_until_expiry(), test_create_access_token_expiry_window(), test_create_refresh_token_roundtrip(), test_login_lockout_constants(), test_redis_key_templates_interpolate(), test_register_request_accepts_valid_input(), test_register_request_rejects_bad_username() (+6 more)

### Community 8 - "Community 8"
Cohesion: 0.13
Nodes (11): _blacklist_token(), _issue_tokens(), logout(), refresh_access_token(), register(), TokenResponse, get_current_claims(), get_current_user() (+3 more)

### Community 9 - "Community 9"
Cohesion: 0.11
Nodes (11): create_access_token(), create_refresh_token(), _create_token(), decode_token(), test_create_access_token_roundtrip(), test_create_access_token_unique_jti(), test_decode_token_rejects_expired_token(), test_decode_token_rejects_foreign_signature() (+3 more)

### Community 10 - "Community 10"
Cohesion: 0.13
Nodes (17): _headers(), test_blacklisted_access_token_is_rejected(), test_chat_rejects_session_owned_by_another_user(), test_chat_reuses_own_session(), test_chat_uses_jwt_user_and_binds_session(), test_documents_list_category_has_separate_cache_key(), test_documents_list_degrades_when_redis_is_down(), test_documents_list_second_request_hits_cache() (+9 more)

### Community 11 - "Community 11"
Cohesion: 0.12
Nodes (16): pinia@^2.1.0, http, auth, app, TokenResponse, useAuthStore, postMock, TOKENS (+8 more)

### Community 12 - "Community 12"
Cohesion: 0.14
Nodes (10): _verify_against_dummy(), hash_password(), _is_too_long(), verify_password(), test_hash_and_verify_password_roundtrip(), test_hash_password_is_salted(), test_hash_password_rejects_over_72_bytes(), test_verify_password_over_72_bytes_is_false() (+2 more)

### Community 13 - "Community 13"
Cohesion: 0.13
Nodes (5): DocxParser, chunks(), test_chunk_indexes_are_sequential(), test_chunks_are_not_pathologically_small(), test_every_section_heading_survives_chunking()

### Community 14 - "Community 14"
Cohesion: 0.10
Nodes (19): compilerOptions, esModuleInterop, isolatedModules, jsx, lib, module, moduleResolution, noEmit (+11 more)

### Community 15 - "Community 15"
Cohesion: 0.18
Nodes (4): BaseParser, ParsedChunk, ParsedDocument, PDFParser

### Community 16 - "Community 16"
Cohesion: 0.15
Nodes (3): _current_window(), _jwt_secret(), RateLimitMiddleware

### Community 17 - "Community 17"
Cohesion: 0.14
Nodes (13): ACCEPTED_SUFFIXES, category, CATEGORY_OPTIONS, documentsStore, feedback, fileInputRef, handleFile(), inferSuffix() (+5 more)

### Community 18 - "Community 18"
Cohesion: 0.18
Nodes (6): _error_response(), setup_exception_handlers(), generic_exception_handler(), http_exception_handler(), validation_exception_handler(), _trace_id()

### Community 19 - "Community 19"
Cohesion: 0.20
Nodes (9): sendMessage(), chatStore, chatStore, listRef, md, createMessage(), useChatStore, ChatRequest (+1 more)

### Community 20 - "Community 20"
Cohesion: 0.29
Nodes (4): PreferenceManager, UserPreference, get_session(), UserPreference

### Community 21 - "Community 21"
Cohesion: 0.18
Nodes (6): ConversationCheckpoint, Document, DocumentChunk, Session, build(), test_no_paragraph_is_dropped()

### Community 22 - "Community 22"
Cohesion: 0.25
Nodes (10): listDocuments(), uploadDocument(), useDocumentsStore, Document, ListDocumentsResponse, Message, MessageRole, SearchResponse (+2 more)

### Community 23 - "Community 23"
Cohesion: 0.18
Nodes (9): _decode_sub(), resolve_rate_limit(), test_anonymous_api_is_limited_per_ip(), test_forged_token_falls_back_to_ip_limit(), test_logged_in_api_is_limited_per_user(), test_login_is_limited_per_ip(), test_login_route_ignores_valid_token(), test_malformed_authorization_header_falls_back_to_ip_limit() (+1 more)

### Community 24 - "Community 24"
Cohesion: 0.15
Nodes (8): allSelected, CATEGORY_OPTIONS, documentsStore, emit, filterCategory, loadError, partiallySelected, emit

### Community 25 - "Community 25"
Cohesion: 0.21
Nodes (6): AppException, AuthException, NotFoundException, ValidationError, test_exception_custom_detail_is_kept(), test_exceptions_are_app_exceptions()

### Community 26 - "Community 26"
Cohesion: 0.18
Nodes (5): _rate_app(), test_anonymous_rate_limit_returns_429_after_30_per_minute(), test_login_rate_limit_returns_429_after_20_per_minute(), test_non_api_paths_are_not_rate_limited(), test_rate_limit_fails_open_when_redis_is_down()

### Community 29 - "Community 29"
Cohesion: 0.20
Nodes (3): FakeResult, FakeSession, fake_get_session()

### Community 32 - "Community 32"
Cohesion: 0.22
Nodes (9): POSTGRES_DB, POSTGRES_PASSWORD, POSTGRES_USER, container_name, environment, image, ports, volumes (+1 more)

### Community 33 - "Community 33"
Cohesion: 0.25
Nodes (7): services, version, volumes, postgres_data, prometheus_data, redis_data, upload_data

### Community 34 - "Community 34"
Cohesion: 0.25
Nodes (8): build, container_name, ports, restart, volumes, context, dockerfile, api

### Community 35 - "Community 35"
Cohesion: 0.25
Nodes (3): documentsStore, uploadZoneRef, isPanelOpen

### Community 39 - "Community 39"
Cohesion: 0.29
Nodes (3): chat_deps(), _FakeGraph, _FakeLearner

### Community 40 - "Community 40"
Cohesion: 0.29
Nodes (7): environment, APP_ENV, DATABASE_URL, LOG_LEVEL, REDIS_URL, SERVE_FRONTEND, ZHIPU_API_KEY

### Community 41 - "Community 41"
Cohesion: 0.29
Nodes (7): command, container_name, image, ports, profiles, volumes, prometheus

### Community 42 - "Community 42"
Cohesion: 0.33
Nodes (5): canSend, chatStore, draft, onKeydown(), submit()

### Community 43 - "Community 43"
Cohesion: 0.33
Nodes (4): fake_get_redis(), client(), ingestion(), redis()

### Community 45 - "Community 45"
Cohesion: 0.53
Nodes (6): interval, retries, test, timeout, healthcheck, healthcheck

### Community 46 - "Community 46"
Cohesion: 0.40
Nodes (4): chatStore, options, PathOption, LearningPath

### Community 47 - "Community 47"
Cohesion: 0.40
Nodes (5): depends_on, postgres, redis, condition, condition

### Community 48 - "Community 48"
Cohesion: 0.40
Nodes (5): container_name, image, ports, volumes, redis

### Community 51 - "Community 51"
Cohesion: 0.50
Nodes (3): allowBuilds, esbuild, vue-demi

## Knowledge Gaps
- **1 isolated node(s):** `backend`
  These have ≤1 connection - possible missing edges. (Counts symbols only; 389 node(s) total have ≤1 connection when file, concept and rationale nodes are included.)
- **18 thin communities (<3 nodes) omitted from report** — run `graphify query` to explore isolated nodes.

## Suggested Questions
_Questions this graph is uniquely positioned to answer:_

- **Why does `ChatClient` connect `Community 2` to `Community 0`, `Community 4`?**
  _High betweenness centrality (0.026) - this node is a cross-community bridge._
- **What connects `backend` to the rest of the system?**
  _1 weakly-connected nodes found - possible missing edges._
- **Should `Community 0` be split into smaller, more focused modules?**
  _Cohesion score 0.07377049180327869 - nodes in this community are weakly interconnected._
- **Why does `get_redis()` connect `Community 8` to `Community 16`, `Community 1`, `Community 4`, `Community 5`?**
  _High betweenness centrality (0.019) - this node is a cross-community bridge._
- **Should `Community 1` be split into smaller, more focused modules?**
  _Cohesion score 0.05519480519480519 - nodes in this community are weakly interconnected._
- **Why does `_FakeRedis` connect `Community 27` to `Community 10`, `Community 43`?**
  _High betweenness centrality (0.016) - this node is a cross-community bridge._
- **Should `Community 2` be split into smaller, more focused modules?**
  _Cohesion score 0.05878084179970972 - nodes in this community are weakly interconnected._