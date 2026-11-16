# Graph Report - final-speedrun  (2026-11-16)

## Corpus Check
- cluster-only mode — file stats not available

## Summary
- 769 nodes · 1468 edges · 46 communities (33 shown, 13 thin omitted)
- Extraction: 95% EXTRACTED · 5% INFERRED · 0% AMBIGUOUS · INFERRED: 73 edges (avg confidence: 0.89)
- Token cost: 0 input · 0 output

## Graph Freshness
- Built from commit: `a3f2cf03`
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
- Community 45

## God Nodes (most connected - your core abstractions)
1. `FakeRedis` - 23 edges
2. `get_redis()` - 19 edges
3. `decode_token()` - 19 edges
4. `compilerOptions` - 18 edges
5. `create_access_token()` - 17 edges
6. `AgentState` - 16 edges
7. `login()` - 16 edges
8. `hash_password()` - 16 edges
9. `_patch()` - 16 edges
10. `_error_app()` - 15 edges

## Surprising Connections (you probably didn't know these)
- `app_error()` --calls--> `PermissionException`  [EXTRACTED]
  backend/tests/test_infra.py → backend/exceptions.py
- `test_exceptions_are_app_exceptions()` --uses--> `PermissionException`  [INFERRED]
  backend/tests/test_infra.py → backend/exceptions.py
- `_rate_app()` --uses--> `RateLimitMiddleware`  [INFERRED]
  backend/tests/test_infra.py → backend/middleware/rate_limit.py
- `_error_app()` --uses--> `RequestIDMiddleware`  [INFERRED]
  backend/tests/test_infra.py → backend/middleware/request_id.py
- `_rate_app()` --uses--> `RequestIDMiddleware`  [INFERRED]
  backend/tests/test_infra.py → backend/middleware/request_id.py

## Import Cycles
- None detected.

## Communities (46 total, 13 thin omitted)

### Community 0 - "Community 0"
Cohesion: 0.06
Nodes (20): chat(), ChatRequest, ChatResponse, DocumentItem, DocumentListResponse, _invalidate_list_cache(), list_documents(), search_documents() (+12 more)

### Community 1 - "Community 1"
Cohesion: 0.05
Nodes (27): fake_get_redis(), chat_deps(), client(), _FakeGraph, _FakeIngestion, _FakeLearner, _FakeManager, _FakeRedis (+19 more)

### Community 2 - "Community 2"
Cohesion: 0.07
Nodes (11): create_zhipu_client(), get_settings(), Settings, BaseParser, ParsedChunk, ParsedDocument, DocxParser, EmbeddingService (+3 more)

### Community 3 - "Community 3"
Cohesion: 0.05
Nodes (41): dependencies, axios@^1.7.0, markdown-it@^14.0.0, pinia@^2.1.0, vue@^3.4.0, @vueuse/core@^10.0.0, devDependencies, jsdom@^31.0.1 (+33 more)

### Community 4 - "Community 4"
Cohesion: 0.14
Nodes (20): build_graph(), route_by_path(), analyze_exam_points(), analyze_understanding_gaps(), compose_response(), execute_tools(), extract_knowledge_points(), _llm_json() (+12 more)

### Community 5 - "Community 5"
Cohesion: 0.06
Nodes (34): POSTGRES_DB, POSTGRES_PASSWORD, POSTGRES_USER, interval, retries, test, timeout, container_name (+26 more)

### Community 6 - "Community 6"
Cohesion: 0.09
Nodes (12): health(), lifespan(), _error_response(), setup_exception_handlers(), generic_exception_handler(), http_exception_handler(), validation_exception_handler(), _trace_id() (+4 more)

### Community 7 - "Community 7"
Cohesion: 0.10
Nodes (14): _verify_against_dummy(), hash_password(), _is_too_long(), verify_password(), test_hash_and_verify_password_roundtrip(), test_hash_password_is_salted(), test_hash_password_rejects_over_72_bytes(), test_login_lockout_constants() (+6 more)

### Community 8 - "Community 8"
Cohesion: 0.14
Nodes (7): PreferenceLearner, PreferenceManager, UserPreference, ConversationCheckpoint, DocumentChunk, Session, UserPreference

### Community 9 - "Community 9"
Cohesion: 0.13
Nodes (11): LoginRequest, FakeRedis, FakeUser, _patch(), test_login_rejects_inactive_user(), test_login_rejects_unknown_user_and_counts_failure(), test_login_returns_429_when_locked_out(), test_login_success_clears_counter() (+3 more)

### Community 10 - "Community 10"
Cohesion: 0.11
Nodes (6): _request_id_app(), test_exception_status_and_default_detail(), test_request_id_is_unique_per_request(), test_request_id_sets_header_and_state(), test_request_id_writes_structured_access_log(), test_ttl_constants()

### Community 11 - "Community 11"
Cohesion: 0.12
Nodes (14): http, auth, app, TokenResponse, useAuthStore, postMock, TOKENS, auth (+6 more)

### Community 12 - "Community 12"
Cohesion: 0.12
Nodes (11): create_access_token(), decode_token(), test_create_access_token_roundtrip(), test_create_access_token_unique_jti(), test_decode_token_rejects_expired_token(), test_decode_token_rejects_foreign_signature(), test_decode_token_rejects_tampered_token(), test_logout_does_not_blacklist_other_users_refresh_token() (+3 more)

### Community 13 - "Community 13"
Cohesion: 0.10
Nodes (20): build, container_name, depends_on, environment, ports, restart, volumes, context (+12 more)

### Community 14 - "Community 14"
Cohesion: 0.10
Nodes (19): compilerOptions, esModuleInterop, isolatedModules, jsx, lib, module, moduleResolution, noEmit (+11 more)

### Community 15 - "Community 15"
Cohesion: 0.22
Nodes (10): _blacklist_token(), _issue_tokens(), login(), logout(), refresh_access_token(), RefreshRequest, register(), TokenResponse (+2 more)

### Community 16 - "Community 16"
Cohesion: 0.15
Nodes (3): _current_window(), _jwt_secret(), RateLimitMiddleware

### Community 17 - "Community 17"
Cohesion: 0.17
Nodes (11): sendMessage(), chatStore, chatStore, listRef, md, createMessage(), useChatStore, ChatRequest (+3 more)

### Community 18 - "Community 18"
Cohesion: 0.14
Nodes (13): ACCEPTED_SUFFIXES, category, CATEGORY_OPTIONS, documentsStore, feedback, fileInputRef, handleFile(), inferSuffix() (+5 more)

### Community 19 - "Community 19"
Cohesion: 0.18
Nodes (9): _decode_sub(), resolve_rate_limit(), test_anonymous_api_is_limited_per_ip(), test_forged_token_falls_back_to_ip_limit(), test_logged_in_api_is_limited_per_user(), test_login_is_limited_per_ip(), test_login_route_ignores_valid_token(), test_malformed_authorization_header_falls_back_to_ip_limit() (+1 more)

### Community 20 - "Community 20"
Cohesion: 0.15
Nodes (8): allSelected, CATEGORY_OPTIONS, documentsStore, emit, filterCategory, loadError, partiallySelected, emit

### Community 21 - "Community 21"
Cohesion: 0.21
Nodes (6): AppException, AuthException, NotFoundException, ValidationError, test_exception_custom_detail_is_kept(), test_exceptions_are_app_exceptions()

### Community 22 - "Community 22"
Cohesion: 0.17
Nodes (7): _error_app(), app_error(), test_app_exception_envelope(), test_http_exception_envelope_and_headers(), test_unhandled_exception_returns_500_with_trace_id(), test_validation_error_envelope(), test_validation_error_with_value_error_ctx_is_json_serializable()

### Community 23 - "Community 23"
Cohesion: 0.32
Nodes (8): listDocuments(), uploadDocument(), useDocumentsStore, Document, ListDocumentsResponse, SearchResponse, SearchResult, UploadResponse

### Community 24 - "Community 24"
Cohesion: 0.18
Nodes (5): _rate_app(), test_anonymous_rate_limit_returns_429_after_30_per_minute(), test_login_rate_limit_returns_429_after_20_per_minute(), test_non_api_paths_are_not_rate_limited(), test_rate_limit_fails_open_when_redis_is_down()

### Community 25 - "Community 25"
Cohesion: 0.22
Nodes (5): RegisterRequest, test_register_request_accepts_valid_input(), test_register_request_rejects_bad_username(), test_register_request_rejects_oversized_password(), test_register_request_rejects_short_password()

### Community 26 - "Community 26"
Cohesion: 0.22
Nodes (3): create_refresh_token(), _create_token(), test_logout_blacklists_access_and_refresh_with_remaining_ttl()

### Community 27 - "Community 27"
Cohesion: 0.20
Nodes (5): seconds_until_expiry(), test_create_access_token_expiry_window(), test_create_refresh_token_roundtrip(), test_seconds_until_expiry_handles_missing_exp(), test_seconds_until_expiry_never_negative()

### Community 28 - "Community 28"
Cohesion: 0.20
Nodes (3): FakeResult, FakeSession, fake_get_session()

### Community 30 - "Community 30"
Cohesion: 0.25
Nodes (4): documentsStore, uploadZoneRef, isPanelOpen, vue

### Community 33 - "Community 33"
Cohesion: 0.33
Nodes (5): canSend, chatStore, draft, onKeydown(), submit()

### Community 34 - "Community 34"
Cohesion: 0.40
Nodes (4): chatStore, options, PathOption, LearningPath

### Community 37 - "Community 37"
Cohesion: 0.50
Nodes (3): allowBuilds, esbuild, vue-demi

## Knowledge Gaps
- **1 isolated node(s):** `backend`
  These have ≤1 connection - possible missing edges. (Counts symbols only; 347 node(s) total have ≤1 connection when file, concept and rationale nodes are included.)
- **13 thin communities (<3 nodes) omitted from report** — run `graphify query` to explore isolated nodes.

## Suggested Questions
_Questions this graph is uniquely positioned to answer:_

- **Why does `get_redis()` connect `Community 0` to `Community 16`, `Community 31`, `Community 15`?**
  _High betweenness centrality (0.022) - this node is a cross-community bridge._
- **What connects `backend` to the rest of the system?**
  _1 weakly-connected nodes found - possible missing edges._
- **Should `Community 0` be split into smaller, more focused modules?**
  _Cohesion score 0.061955965181771634 - nodes in this community are weakly interconnected._
- **Why does `vue` connect `Community 30` to `Community 33`, `Community 3`, `Community 11`, `Community 17`, `Community 18`, `Community 20`, `Community 23`?**
  _High betweenness centrality (0.017) - this node is a cross-community bridge._
- **Should `Community 1` be split into smaller, more focused modules?**
  _Cohesion score 0.05143191116306254 - nodes in this community are weakly interconnected._
- **Should `Community 2` be split into smaller, more focused modules?**
  _Cohesion score 0.07058823529411765 - nodes in this community are weakly interconnected._
- **Should `Community 3` be split into smaller, more focused modules?**
  _Cohesion score 0.05333333333333334 - nodes in this community are weakly interconnected._