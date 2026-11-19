# Graph Report - final-speedrun  (2026-11-19)

## Corpus Check
- cluster-only mode — file stats not available

## Summary
- 2162 nodes · 4788 edges · 108 communities (86 shown, 22 thin omitted)
- Extraction: 95% EXTRACTED · 5% INFERRED · 0% AMBIGUOUS · INFERRED: 244 edges (avg confidence: 0.88)
- Token cost: 0 input · 0 output

## Graph Freshness
- Built from commit: `724a1c8b`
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
- Community 52
- Community 53
- Community 54
- Community 55
- Community 56
- Community 57
- Community 58
- Community 59
- Community 60
- Community 61
- Community 62
- Community 63
- Community 64
- Community 65
- Community 66
- Community 67
- Community 68
- Community 69
- Community 70
- Community 71
- Community 72
- Community 73
- Community 74
- Community 75
- Community 76
- Community 77
- Community 78
- Community 79
- Community 80
- Community 81
- Community 82
- Community 83
- Community 84
- Community 85
- Community 86
- Community 87
- Community 88
- Community 89
- Community 90
- Community 91
- Community 92
- Community 93
- Community 94
- Community 95
- Community 96
- Community 97
- Community 98
- Community 99
- Community 100
- Community 102
- Community 107

## God Nodes (most connected - your core abstractions)
1. `headers_for()` - 48 edges
2. `make_db()` - 34 edges
3. `useChatStore` - 34 edges
4. `NotebookService` - 33 edges
5. `get_session()` - 32 edges
6. `db()` - 31 edges
7. `vitest` - 31 edges
8. `cleanup_user()` - 30 edges
9. `unique_user()` - 27 edges
10. `pinia` - 27 edges

## Surprising Connections (you probably didn't know these)
- `useChatStore` --indirect_call--> `pinConversation()`  [INFERRED]
  frontend/src/stores/chat.ts → frontend/src/views/NotebookWorkspace.vue
- `useChatStore` --indirect_call--> `removeConversation()`  [INFERRED]
  frontend/src/stores/chat.ts → frontend/src/views/NotebookWorkspace.vue
- `useChatStore` --indirect_call--> `renameConversation()`  [INFERRED]
  frontend/src/stores/chat.ts → frontend/src/views/NotebookWorkspace.vue
- `useChatStore` --indirect_call--> `selectConversation()`  [INFERRED]
  frontend/src/stores/chat.ts → frontend/src/views/NotebookWorkspace.vue
- `useChatStore` --indirect_call--> `regenerate()`  [INFERRED]
  frontend/src/stores/chat.ts → frontend/src/components/ChatBox/MessageList.vue

## Import Cycles
- None detected.

## Communities (108 total, 22 thin omitted)

### Community 0 - "Community 0"
Cohesion: 0.05
Nodes (25): get_preference(), PreferenceUpdate, _require_self(), update_preference(), PreferenceLearner, _drop_cache(), PreferenceManager, _read_cache() (+17 more)

### Community 1 - "Community 1"
Cohesion: 0.07
Nodes (49): marks, T, notes, passInput, submit, tSubmit, userInput, modalInput (+41 more)

### Community 2 - "Community 2"
Cohesion: 0.05
Nodes (49): deleteNotebookFile(), NotebookUploadResponse, setNotebookFileEnabled(), ADR-0001, uploadNotebookFile(), createNotebook(), CreateNotebookResponse, deleteNotebook() (+41 more)

### Community 3 - "Community 3"
Cohesion: 0.06
Nodes (39): t, timings, out, FIXTURE, out, out, out, out (+31 more)

### Community 4 - "Community 4"
Cohesion: 0.06
Nodes (30): headers_for(), _list_ids(), _new_conversation(), test_assistant_message_persists_selected_tools(), test_assistant_message_persists_stages(), test_conversation_can_be_renamed(), test_conversation_list_is_scoped_and_counted(), test_conversation_messages_include_sources() (+22 more)

### Community 5 - "Community 5"
Cohesion: 0.05
Nodes (39): axios@^1.7.0, dispatch(), parseSseFrame(), readErrorResponse(), streamNotebookChat(), API_ERROR_EVENT, ApiErrorBody, ApiRequestError (+31 more)

### Community 6 - "Community 6"
Cohesion: 0.07
Nodes (10): ChatRepository, NotebookService, test_conversation_checkpoints_table_is_gone_or_empty(), test_conversation_pin_and_rename_in_real_db(), test_delete_conversation_removes_messages_in_real_db(), test_history_survives_restart_with_new_instances(), test_migration_006_conversation_pin_is_idempotent(), test_retrieval_only_hits_current_notebook() (+2 more)

### Community 7 - "Community 7"
Cohesion: 0.07
Nodes (24): AppException, AuthException, NotFoundException, PermissionException, ValidationError, ChatResult, ChatTurn, delete_conversation() (+16 more)

### Community 8 - "Community 8"
Cohesion: 0.06
Nodes (41): dependencies, katex@^0.19.1, markdown-it@^14.0.0, pinia@^2.1.0, vue@^3.4.0, @vueuse/core@^10.0.0, devDependencies, jsdom@^31.0.1 (+33 more)

### Community 9 - "Community 9"
Cohesion: 0.09
Nodes (27): listConversations(), loadConversationMessages(), conversationStorageKey(), createMessage(), isCancelled(), messageOf(), sortConversations(), statusOf() (+19 more)

### Community 10 - "Community 10"
Cohesion: 0.08
Nodes (13): completion(), FakeIngestion, FakeLearner, FakeLLM, FakeNotebookService, FakePreferenceManager, install_agent_deps(), install_api_deps() (+5 more)

### Community 11 - "Community 11"
Cohesion: 0.07
Nodes (22): resolve_rate_limit(), _error_app(), _request_id_app(), test_anonymous_api_is_limited_per_ip(), test_app_exception_envelope(), test_exception_custom_detail_is_kept(), test_exception_status_and_default_detail(), test_exceptions_are_app_exceptions() (+14 more)

### Community 12 - "Community 12"
Cohesion: 0.14
Nodes (17): stage(), build_graph(), route_by_path(), _analysis_summary(), analyze_exam_points(), analyze_understanding_gaps(), compose_response(), _emit() (+9 more)

### Community 13 - "Community 13"
Cohesion: 0.08
Nodes (28): authHeaders(), ChatStreamHandlers, deleteConversation(), ErrorBody, openStream(), streamUrl(), ADR-0001, updateConversation() (+20 more)

### Community 14 - "Community 14"
Cohesion: 0.07
Nodes (20): parse_sse(), _FailingGraph, _RecordingTool, _seed_sources(), test_chat_request_contract_has_no_user_id_or_document_ids(), test_conversation_from_another_notebook_is_404(), test_done_frame_carries_conversation_id(), test_execute_tools_advances_retry_counter() (+12 more)

### Community 15 - "Community 15"
Cohesion: 0.07
Nodes (19): chat_deps(), client(), _FakeGraph, _FakeManager, _headers(), manager(), redis(), test_blacklisted_access_token_is_rejected() (+11 more)

### Community 16 - "Community 16"
Cohesion: 0.10
Nodes (10): BaseParser, ParsedChunk, ParsedDocument, DocxParser, PDFParser, chunks(), test_chunk_indexes_are_sequential(), test_chunks_are_not_pathologically_small() (+2 more)

### Community 17 - "Community 17"
Cohesion: 0.11
Nodes (16): drop_legacy_tables(), DropReport, main(), down(), main(), up(), down(), main() (+8 more)

### Community 18 - "Community 18"
Cohesion: 0.08
Nodes (16): create_access_token(), create_refresh_token(), _create_token(), decode_token(), seconds_until_expiry(), test_create_access_token_expiry_window(), test_create_access_token_roundtrip(), test_create_access_token_unique_jti() (+8 more)

### Community 19 - "Community 19"
Cohesion: 0.15
Nodes (17): cleanup_user(), db_available(), docx_bytes(), execute(), fetch_all(), fetch_scalar(), make_db(), session_factory() (+9 more)

### Community 20 - "Community 20"
Cohesion: 0.07
Nodes (27): activeNotebookId, auth, backToNotebooks(), clearWorkspaceState(), openNotebook(), persistActiveNotebook(), app, auth (+19 more)

### Community 21 - "Community 21"
Cohesion: 0.10
Nodes (14): create_notebook(), delete_notebook(), get_notebook(), list_notebooks(), NotebookCreateRequest, NotebookDetail, NotebookFileItem, NotebookListResponse (+6 more)

### Community 22 - "Community 22"
Cohesion: 0.08
Nodes (12): RegisterRequest, FakeResult, FakeSession, fake_get_session(), test_login_lockout_constants(), test_redis_key_templates_interpolate(), test_register_request_accepts_valid_input(), test_register_request_rejects_bad_username() (+4 more)

### Community 23 - "Community 23"
Cohesion: 0.08
Nodes (8): FileEnabledUpdate, remove_file_from_notebook(), set_file_enabled(), upload_file_to_notebook(), UploadFileResponse, get_current_claims(), get_current_user(), _unauthorized()

### Community 24 - "Community 24"
Cohesion: 0.15
Nodes (20): state, state, state, state, storageState, VIEWPORTS, alphaPath, fixPath (+12 more)

### Community 25 - "Community 25"
Cohesion: 0.24
Nodes (19): headers_for(), make_client(), unique_user(), _create_notebook(), _drop_legacy_tables(), _load_migration(), _seed_old_document(), test_delete_file_endpoint_removes_last_reference() (+11 more)

### Community 26 - "Community 26"
Cohesion: 0.11
Nodes (10): ChatClient, _client(), handler(), _completion(), test_different_session_id_sends_different_header(), test_json_call_also_carries_session_header(), handler(), test_no_header_when_provider_does_not_need_one() (+2 more)

### Community 27 - "Community 27"
Cohesion: 0.12
Nodes (10): FakeRedis, FakeUser, _patch(), test_login_rejects_inactive_user(), test_login_success_clears_counter(), test_login_wrong_password_increments_counter_with_ttl(), test_logout_is_idempotent_for_invalid_refresh_token(), test_refresh_rejects_access_token() (+2 more)

### Community 29 - "Community 29"
Cohesion: 0.18
Nodes (13): _blacklist_token(), _issue_tokens(), login(), LoginRequest, logout(), refresh_access_token(), RefreshRequest, register() (+5 more)

### Community 30 - "Community 30"
Cohesion: 0.12
Nodes (4): _current_window(), _jwt_secret(), RateLimitMiddleware, RequestIDMiddleware

### Community 31 - "Community 31"
Cohesion: 0.12
Nodes (4): FileIngestionService, FileService, make_services(), StubEmbedding

### Community 32 - "Community 32"
Cohesion: 0.14
Nodes (12): _completion(), _install_client(), handler(), _Msg, _reply(), _sse_body(), _state(), test_compose_response_uses_openai_message_roles() (+4 more)

### Community 33 - "Community 33"
Cohesion: 0.11
Nodes (14): chatStore, clearCopyTimer(), copiedMessageId, copyMessage(), failedMessageId, isLastMessage(), listRef, regenerate() (+6 more)

### Community 34 - "Community 34"
Cohesion: 0.16
Nodes (19): cancelDelete(), cancelRename(), closeRow(), commitRename(), confirmCancelRef, confirmDelete(), draftTitle, emit (+11 more)

### Community 35 - "Community 35"
Cohesion: 0.16
Nodes (8): _tool_call(), analogy_generator(), _call_llm(), comparison_generator(), exam_point_analyzer(), knowledge_explainer(), quiz_generator(), tool_session()

### Community 36 - "Community 36"
Cohesion: 0.14
Nodes (10): _verify_against_dummy(), hash_password(), _is_too_long(), verify_password(), test_hash_and_verify_password_roundtrip(), test_hash_password_is_salted(), test_hash_password_rejects_over_72_bytes(), test_verify_password_over_72_bytes_is_false() (+2 more)

### Community 37 - "Community 37"
Cohesion: 0.10
Nodes (12): useAuthStore, postMock, TOKENS, api, auth, createInputRef, emit, isCreating (+4 more)

### Community 38 - "Community 38"
Cohesion: 0.18
Nodes (9): Chunk, Conversation, DocumentFile, Message, Notebook, NotebookFile, UserPreference, test_category_concept_is_gone_from_new_api_and_models() (+1 more)

### Community 39 - "Community 39"
Cohesion: 0.10
Nodes (19): compilerOptions, esModuleInterop, isolatedModules, jsx, lib, module, moduleResolution, noEmit (+11 more)

### Community 40 - "Community 40"
Cohesion: 0.14
Nodes (17): bFileIntact, cases, state, sourcesOf(), alphaContent, alphaFile, alphaStill, dedupeStillListed (+9 more)

### Community 41 - "Community 41"
Cohesion: 0.14
Nodes (8): Settings, _clean_env(), _settings(), test_db_echo_can_be_switched_on(), test_db_echo_defaults_to_false(), test_db_echo_reads_env_var(), test_engine_echo_follows_db_echo_not_app_env(), test_existing_env_file_still_loads_with_db_echo_absent()

### Community 42 - "Community 42"
Cohesion: 0.18
Nodes (8): _decode_sub(), _json(), check(), main(), make_client(), sse_round(), start_server(), stop_server()

### Community 43 - "Community 43"
Cohesion: 0.23
Nodes (8): _ensure_default_notebook(), _hash_file(), main(), migrate(), _migrate_document(), MigrationReport, _resolve_source_path(), _suffix()

### Community 44 - "Community 44"
Cohesion: 0.11
Nodes (5): FakeRedis, client(), redis(), client(), redis()

### Community 45 - "Community 45"
Cohesion: 0.18
Nodes (5): FakeSession, _install(), test_cancellation_rolls_back_and_closes(), test_error_path_rolls_back(), test_normal_path_commits()

### Community 46 - "Community 46"
Cohesion: 0.15
Nodes (12): goHome(), openWorkspace(), pages, results, state, waitAnswer(), goHome(), openNotebook() (+4 more)

### Community 47 - "Community 47"
Cohesion: 0.20
Nodes (14): beforeStore, caseUpload(), escaped, FIX, listStore(), state, FIX, listStore() (+6 more)

### Community 48 - "Community 48"
Cohesion: 0.17
Nodes (7): _chunk(), _install_streaming_llm(), handler(), _state(), test_compose_appends_assistant_message_to_state(), test_empty_answer_does_not_append_message(), test_second_turn_sees_previous_assistant_answer()

### Community 49 - "Community 49"
Cohesion: 0.19
Nodes (9): ChatSource, ConversationItem, ConversationListResponse, get_conversation_messages(), get_conversations(), MessageItem, MessageListResponse, list_conversations() (+1 more)

### Community 50 - "Community 50"
Cohesion: 0.13
Nodes (12): conversations, DIST, files, frame(), messagesByConversation, MIME, ADR-0001, NOTEBOOK (+4 more)

### Community 51 - "Community 51"
Cohesion: 0.18
Nodes (7): ChatRequest, api_client(), test_corrupt_file_gives_readable_error(), test_empty_message_is_rejected_by_schema(), test_normal_message_passes_schema(), test_oversized_filename_is_rejected_not_500(), test_oversized_message_is_rejected_by_schema()

### Community 52 - "Community 52"
Cohesion: 0.18
Nodes (6): _error_response(), setup_exception_handlers(), generic_exception_handler(), http_exception_handler(), validation_exception_handler(), _trace_id()

### Community 54 - "Community 54"
Cohesion: 0.21
Nodes (13): call(), createNotebook(), describe(), login(), parseSseChunk(), readStream(), refresh(), register() (+5 more)

### Community 55 - "Community 55"
Cohesion: 0.17
Nodes (11): FIX, mk(), state, ts, API, createNotebook(), DATA_DIR, register() (+3 more)

### Community 56 - "Community 56"
Cohesion: 0.12
Nodes (14): beforeFile, f1, f2, fx, hitA1, hitA2, hitA2After, offFile (+6 more)

### Community 57 - "Community 57"
Cohesion: 0.27
Nodes (13): canExport, chatStore, exportConversation(), buildConversationMarkdown(), conversationTitle(), downloadMarkdown(), exportFileName(), FALLBACK_TITLE (+5 more)

### Community 58 - "Community 58"
Cohesion: 0.18
Nodes (4): _make_http_client(), clear(), client(), peek()

### Community 59 - "Community 59"
Cohesion: 0.21
Nodes (7): lifespan(), main(), sweep_orphan_files(), close_db(), init_db(), close_redis(), init_redis()

### Community 60 - "Community 60"
Cohesion: 0.15
Nodes (13): authCases, confirmed, envFailures, FIX, health(), judge(), put(), req() (+5 more)

### Community 61 - "Community 61"
Cohesion: 0.19
Nodes (4): create_chat_client(), create_zhipu_client(), get_chat_client(), EmbeddingService

### Community 62 - "Community 62"
Cohesion: 0.30
Nodes (11): get_settings(), check(), create_notebook(), db_exec(), _db_exec(), _db_rows(), db_scalar(), _fresh_engine() (+3 more)

### Community 63 - "Community 63"
Cohesion: 0.18
Nodes (12): doneFrame, stamp, state, FIX, goHome(), openWorkspace(), results, state (+4 more)

### Community 64 - "Community 64"
Cohesion: 0.19
Nodes (4): Handler, main(), _Msg, state()

### Community 65 - "Community 65"
Cohesion: 0.23
Nodes (5): _iso(), test_aware_datetime_is_preserved(), test_naive_utc_gets_timezone_marker(), test_none_stays_none(), test_serialized_value_round_trips_to_same_instant()

### Community 66 - "Community 66"
Cohesion: 0.17
Nodes (11): aIds, f1, f2, ids, leaked, orphanCandidates, orphanEvidence, realOrphans (+3 more)

### Community 67 - "Community 67"
Cohesion: 0.18
Nodes (5): _rate_app(), test_anonymous_rate_limit_returns_429_after_30_per_minute(), test_login_rate_limit_returns_429_after_20_per_minute(), test_non_api_paths_are_not_rate_limited(), test_rate_limit_fails_open_when_redis_is_down()

### Community 68 - "Community 68"
Cohesion: 0.20
Nodes (6): cancelBtn(), cancelQuietly(), chatRequests, results, state, BASE

### Community 70 - "Community 70"
Cohesion: 0.22
Nodes (7): cases, FIX, listFiles(), req(), results, state, DATA_DIR

### Community 71 - "Community 71"
Cohesion: 0.22
Nodes (7): canSend, chatStore, draft, isTouch, onKeydown(), placeholder, submit()

### Community 72 - "Community 72"
Cohesion: 0.22
Nodes (6): estimate_tokens(), select_recent(), test_estimate_tokens_counts_cjk_and_ascii_differently(), test_select_recent_keeps_everything_within_budget(), test_select_recent_keeps_floor_when_budget_is_tight(), test_single_huge_message_never_truncates_to_zero()

### Community 74 - "Community 74"
Cohesion: 0.22
Nodes (9): POSTGRES_DB, POSTGRES_PASSWORD, POSTGRES_USER, container_name, environment, image, ports, volumes (+1 more)

### Community 75 - "Community 75"
Cohesion: 0.31
Nodes (8): cleanupUser(), fixDir, orphans, removed, state, call(), getNotebook(), login()

### Community 77 - "Community 77"
Cohesion: 0.32
Nodes (3): done(), sources(), token()

### Community 78 - "Community 78"
Cohesion: 0.25
Nodes (7): services, version, volumes, postgres_data, prometheus_data, redis_data, upload_data

### Community 79 - "Community 79"
Cohesion: 0.25
Nodes (8): build, container_name, ports, restart, volumes, context, dockerfile, api

### Community 80 - "Community 80"
Cohesion: 0.33
Nodes (4): chat(), chat_stream(), ChatResponse, _turn()

### Community 85 - "Community 85"
Cohesion: 0.29
Nodes (7): environment, APP_ENV, DATABASE_URL, LOG_LEVEL, REDIS_URL, SERVE_FRONTEND, ZHIPU_API_KEY

### Community 86 - "Community 86"
Cohesion: 0.29
Nodes (7): command, container_name, image, ports, profiles, volumes, prometheus

### Community 87 - "Community 87"
Cohesion: 0.29
Nodes (4): api, chatApi, CONVERSATION, filesApi

### Community 89 - "Community 89"
Cohesion: 0.53
Nodes (6): interval, retries, test, timeout, healthcheck, healthcheck

### Community 90 - "Community 90"
Cohesion: 0.33
Nodes (6): put(), put(), put(), put(), put(), record()

### Community 91 - "Community 91"
Cohesion: 0.40
Nodes (4): chatStore, options, PathOption, LearningPath

### Community 92 - "Community 92"
Cohesion: 0.40
Nodes (3): error(), _frame(), _sse_frames()

### Community 94 - "Community 94"
Cohesion: 0.40
Nodes (5): depends_on, postgres, redis, condition, condition

### Community 95 - "Community 95"
Cohesion: 0.40
Nodes (5): container_name, image, ports, volumes, redis

### Community 98 - "Community 98"
Cohesion: 0.50
Nodes (3): allowBuilds, esbuild, vue-demi

## Knowledge Gaps
- **6 isolated node(s):** `backend`, `ADR-0001`, `ADR-0001`, `ADR-0001`, `ADR-0001` (+1 more)
  These have ≤1 connection - possible missing edges. (Counts symbols only; 996 node(s) total have ≤1 connection when file, concept and rationale nodes are included.)
- **22 thin communities (<3 nodes) omitted from report** — run `graphify query` to explore isolated nodes.

## Suggested Questions
_Questions this graph is uniquely positioned to answer:_

- **Why does `playwright` connect `Community 3` to `Community 8`, `Community 1`, `Community 54`, `Community 55`?**
  _High betweenness centrality (0.073) - this node is a cross-community bridge._
- **Are the 5 inferred relationships involving `useChatStore` (e.g. with `regenerate()` and `pinConversation()`) actually correct?**
  _`useChatStore` has 5 INFERRED edges - model-reasoned connections that need verification._
- **What connects `backend`, `ADR-0001`, `ADR-0001` to the rest of the system?**
  _6 weakly-connected nodes found - possible missing edges._
- **Should `Community 0` be split into smaller, more focused modules?**
  _Cohesion score 0.05052631578947368 - nodes in this community are weakly interconnected._
- **Why does `vue` connect `Community 20` to `Community 33`, `Community 34`, `Community 2`, `Community 5`, `Community 37`, `Community 71`, `Community 8`, `Community 9`, `Community 57`?**
  _High betweenness centrality (0.032) - this node is a cross-community bridge._
- **Are the 15 inferred relationships involving `NotebookService` (e.g. with `delete_conversation()` and `list_conversations()`) actually correct?**
  _`NotebookService` has 15 INFERRED edges - model-reasoned connections that need verification._
- **Should `Community 1` be split into smaller, more focused modules?**
  _Cohesion score 0.07042253521126761 - nodes in this community are weakly interconnected._