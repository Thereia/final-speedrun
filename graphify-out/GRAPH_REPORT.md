# Graph Report - final-speedrun  (2026-11-16)

## Corpus Check
- cluster-only mode — file stats not available

## Summary
- 398 nodes · 694 edges · 27 communities (19 shown, 8 thin omitted)
- Extraction: 92% EXTRACTED · 8% INFERRED · 0% AMBIGUOUS · INFERRED: 56 edges (avg confidence: 0.88)
- Token cost: 0 input · 0 output

## Graph Freshness
- Built from commit: `e495f479`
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
- Community 26

## God Nodes (most connected - your core abstractions)
1. `compilerOptions` - 18 edges
2. `AgentState` - 17 edges
3. `PreferenceManager` - 12 edges
4. `build_graph()` - 12 edges
5. `ParsedDocument` - 11 edges
6. `PreferenceLearner` - 11 edges
7. `create_zhipu_client()` - 11 edges
8. `vue` - 11 edges
9. `UserPreference` - 10 edges
10. `DocumentIngestionService` - 9 edges

## Surprising Connections (you probably didn't know these)
- `PreferenceManager` --uses--> `UserPreference`  [INFERRED]
  backend/preferences/manager.py → backend/storage/models.py
- `chat()` --uses--> `AgentState`  [INFERRED]
  backend/api/chat.py → backend/agent/state.py
- `DocxParser` --uses--> `ParsedDocument`  [INFERRED]
  backend/parsers/docx_parser.py → backend/parsers/base.py
- `PDFParser` --uses--> `ParsedDocument`  [INFERRED]
  backend/parsers/pdf_parser.py → backend/parsers/base.py
- `build_graph()` --uses--> `AgentState`  [INFERRED]
  backend/agent/graph.py → backend/agent/state.py

## Import Cycles
- None detected.

## Communities (27 total, 8 thin omitted)

### Community 0 - "Community 0"
Cohesion: 0.07
Nodes (11): BaseParser, ParsedChunk, ParsedDocument, DocxParser, EmbeddingService, DocumentIngestionService, PDFParser, ConversationCheckpoint (+3 more)

### Community 1 - "Community 1"
Cohesion: 0.14
Nodes (20): build_graph(), route_by_path(), analyze_exam_points(), analyze_understanding_gaps(), compose_response(), execute_tools(), extract_knowledge_points(), _llm_json() (+12 more)

### Community 2 - "Community 2"
Cohesion: 0.08
Nodes (11): create_zhipu_client(), get_settings(), Settings, health(), lifespan(), close_db(), init_db(), close_redis() (+3 more)

### Community 3 - "Community 3"
Cohesion: 0.06
Nodes (34): POSTGRES_DB, POSTGRES_PASSWORD, POSTGRES_USER, interval, retries, test, timeout, container_name (+26 more)

### Community 4 - "Community 4"
Cohesion: 0.15
Nodes (7): get_preference(), PreferenceUpdate, update_preference(), PreferenceLearner, PreferenceManager, UserPreference, get_session()

### Community 5 - "Community 5"
Cohesion: 0.10
Nodes (25): dependencies, axios@^1.7.0, markdown-it@^14.0.0, vue@^3.4.0, @vueuse/core@^10.0.0, devDependencies, @types/markdown-it@^14.0.0, typescript@^5.3.0 (+17 more)

### Community 6 - "Community 6"
Cohesion: 0.13
Nodes (9): chat(), ChatRequest, ChatResponse, DocumentItem, DocumentListResponse, list_documents(), search_documents(), upload_document() (+1 more)

### Community 7 - "Community 7"
Cohesion: 0.10
Nodes (20): build, container_name, depends_on, environment, ports, restart, volumes, context (+12 more)

### Community 8 - "Community 8"
Cohesion: 0.10
Nodes (19): compilerOptions, esModuleInterop, isolatedModules, jsx, lib, module, moduleResolution, noEmit (+11 more)

### Community 9 - "Community 9"
Cohesion: 0.22
Nodes (12): sendMessage(), chatStore, options, PathOption, createMessage(), useChatStore, ChatRequest, ChatResponse (+4 more)

### Community 10 - "Community 10"
Cohesion: 0.14
Nodes (13): ACCEPTED_SUFFIXES, category, CATEGORY_OPTIONS, documentsStore, feedback, fileInputRef, handleFile(), inferSuffix() (+5 more)

### Community 11 - "Community 11"
Cohesion: 0.15
Nodes (7): pinia@^2.1.0, documentsStore, uploadZoneRef, app, isPanelOpen, pinia, vue

### Community 12 - "Community 12"
Cohesion: 0.15
Nodes (8): allSelected, CATEGORY_OPTIONS, documentsStore, emit, filterCategory, loadError, partiallySelected, emit

### Community 13 - "Community 13"
Cohesion: 0.27
Nodes (8): listDocuments(), uploadDocument(), http, useDocumentsStore, Document, ListDocumentsResponse, SearchResponse, UploadResponse

### Community 14 - "Community 14"
Cohesion: 0.29
Nodes (3): get_resource(), main(), slow_operation()

### Community 15 - "Community 15"
Cohesion: 0.32
Nodes (5): API_ERROR_EVENT, ApiErrorBody, ApiRequestError, normalizeError(), pickDetailMessage()

### Community 16 - "Community 16"
Cohesion: 0.25
Nodes (4): chatStore, chatStore, listRef, md

### Community 17 - "Community 17"
Cohesion: 0.33
Nodes (5): canSend, chatStore, draft, onKeydown(), submit()

### Community 18 - "Community 18"
Cohesion: 0.50
Nodes (3): allowBuilds, esbuild, vue-demi

## Knowledge Gaps
- **1 isolated node(s):** `backend`
  These have ≤1 connection - possible missing edges. (Counts symbols only; 180 node(s) total have ≤1 connection when file, concept and rationale nodes are included.)
- **8 thin communities (<3 nodes) omitted from report** — run `graphify query` to explore isolated nodes.

## Suggested Questions
_Questions this graph is uniquely positioned to answer:_

- **Why does `vue` connect `Community 11` to `Community 5`, `Community 9`, `Community 10`, `Community 12`, `Community 13`, `Community 16`, `Community 17`?**
  _High betweenness centrality (0.035) - this node is a cross-community bridge._
- **Are the 12 inferred relationships involving `AgentState` (e.g. with `build_graph()` and `route_by_path()`) actually correct?**
  _`AgentState` has 12 INFERRED edges - model-reasoned connections that need verification._
- **What connects `backend` to the rest of the system?**
  _1 weakly-connected nodes found - possible missing edges._
- **Should `Community 0` be split into smaller, more focused modules?**
  _Cohesion score 0.07111756168359942 - nodes in this community are weakly interconnected._
- **Why does `DocumentIngestionService` connect `Community 0` to `Community 1`, `Community 6`?**
  _High betweenness centrality (0.013) - this node is a cross-community bridge._
- **Are the 3 inferred relationships involving `PreferenceManager` (e.g. with `PreferenceLearner` and `UserPreference`) actually correct?**
  _`PreferenceManager` has 3 INFERRED edges - model-reasoned connections that need verification._
- **Should `Community 1` be split into smaller, more focused modules?**
  _Cohesion score 0.13655761024182078 - nodes in this community are weakly interconnected._