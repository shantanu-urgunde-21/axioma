/* Comeback Helper — Archival Theme + Vis.js Interactive Knowledge Graph */

(() => {
    const buildMeta = document.querySelector('meta[name="build-mode"]');
    const IS_STATIC = buildMeta && buildMeta.content === 'static';

    const PIGMENT_BY_KIND = {
        Statement: '#8b3d52',
        Definition: '#4d6b47',
        Object: '#466370',
        Method: '#9e7335',
        Formula: '#a85548',
        Proof: '#344d38',
        Example: '#6e5c78',
    };

    const PROJECTION_TITLES = {
        all: 'FIG. I — MATHEMATICAL ATLAS (ALL RELATIONS)',
        prereq: 'FIG. II — PREREQUISITE & PROOF DAG',
        spec: 'FIG. III — SPECIALIZATION TREE',
        equiv: 'FIG. IV — EQUIVALENCE & CHARACTERIZATION CLUSTERS',
    };

    const state = {
        projection: 'all',
        course: '',
        kind: '',
        search: '',
        hideIsolated: true,
        selectedId: null,
        graphData: { nodes: [], edges: [], equivalence_clusters: [], stats: { nodes: 0, edges: 0 } },
        notes: [],
        network: null,
        nodesDataset: null,
        edgesDataset: null,
        currentSolver: null,
        baseNodes: [],
        baseEdges: [],
    };

    /* ------------------------------------------------------------------
     * Unified DataSource (live /api/v1/* or static ./data/*.json)
     * ------------------------------------------------------------------ */

    const DataSource = {
        async getGraph(projection, course, kind) {
            if (IS_STATIC) {
                const res = await fetch(`./data/atlas/graph_${projection}.json`);
                const data = await res.json();
                if (!course && !kind) return data;
                const keep = new Set(
                    data.nodes
                        .filter((n) => (!course || (n.courses || []).includes(course)) && (!kind || n.kind === kind))
                        .map((n) => n.id)
                );
                const nodes = data.nodes.filter((n) => keep.has(n.id));
                const edges = data.edges.filter((e) => keep.has(e.source) && keep.has(e.target));
                return { ...data, nodes, edges, stats: { nodes: nodes.length, edges: edges.length } };
            }
            const params = new URLSearchParams({ projection });
            if (course) params.set('course', course);
            if (kind) params.set('kind', kind);
            const res = await fetch(`/api/v1/atlas/graph?${params}`);
            return res.json();
        },

        async getConcept(id) {
            if (IS_STATIC) {
                const node = state.graphData.nodes.find((n) => n.id === id);
                if (!node) return null;
                const labelOf = (cid) => (state.graphData.nodes.find((x) => x.id === cid)?.label || cid);
                const outgoing = state.graphData.edges
                    .filter((e) => e.source === id)
                    .map((e) => ({ other_id: e.target, other_label: labelOf(e.target), relation: e.relation, quote: e.quote }));
                const incoming = state.graphData.edges
                    .filter((e) => e.target === id)
                    .map((e) => ({ other_id: e.source, other_label: labelOf(e.source), relation: e.relation, quote: e.quote }));
                return { concept: node, aliases: [], mentions: [], outgoing_edges: outgoing, incoming_edges: incoming };
            }
            const res = await fetch(`/api/v1/atlas/concepts/${encodeURIComponent(id)}`);
            if (!res.ok) return null;
            return res.json();
        },

        async getHealth() {
            const url = IS_STATIC ? './data/atlas/health.json' : '/api/v1/atlas/health';
            const res = await fetch(url);
            return res.json();
        },

        async getCourses() {
            const url = IS_STATIC ? './data/vault/courses.json' : '/api/v1/vault/courses';
            const res = await fetch(url);
            return res.json();
        },

        async getNotes(course = '') {
            if (IS_STATIC) {
                const res = await fetch('./data/vault/notes.json');
                const data = await res.json();
                return course ? { notes: data.notes.filter((n) => n.course === course) } : data;
            }
            const qs = course ? `?course=${encodeURIComponent(course)}` : '';
            const res = await fetch(`/api/v1/vault/notes${qs}`);
            return res.json();
        },

        async getNoteContent(relPath) {
            if (IS_STATIC) {
                return { rel_path: relPath, title: relPath, content: '_Static archive mode: connect live server to inspect full Markdown folios._', mentions: [] };
            }
            const res = await fetch(`/api/v1/vault/note?rel_path=${encodeURIComponent(relPath)}`);
            return res.json();
        },

        async getReviews() {
            if (IS_STATIC) return { items: [] };
            const res = await fetch('/api/v1/review?status=open');
            return res.json();
        },

        async resolveReview(id, action) {
            const res = await fetch(`/api/v1/review/${id}/resolve`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ action }),
            });
            return res.json();
        },
    };

    /* ------------------------------------------------------------------
     * Helpers
     * ------------------------------------------------------------------ */

    function escapeHtml(str) {
        return String(str || '').replace(/[&<>"']/g, (c) => ({
            '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
        }[c]));
    }

    function renderMath(el) {
        if (!el || typeof renderMathInElement !== 'function') return;
        renderMathInElement(el, {
            delimiters: [
                { left: '$$', right: '$$', display: true },
                { left: '$', right: '$', display: false },
            ],
            throwOnError: false,
        });
    }

    function computeNodeDepths(nodes, edges) {
        const outgoing = new Map(nodes.map((n) => [n.id, []]));
        edges.forEach((e) => {
            if (outgoing.has(e.source)) outgoing.get(e.source).push(e.target);
        });
        const depths = new Map();
        const visiting = new Set();
        function depthOf(id) {
            if (depths.has(id)) return depths.get(id);
            if (visiting.has(id)) return 0;
            visiting.add(id);
            let d = 0;
            for (const t of outgoing.get(id) || []) {
                d = Math.max(d, 1 + depthOf(t));
            }
            visiting.delete(id);
            depths.set(id, d);
            return d;
        }
        nodes.forEach((n) => depthOf(n.id));
        return depths;
    }

    function depthFillColor(t) {
        // Warm vellum (#f4ecda) at foundational roots -> soft hellebore rose (#d9b5b8) at higher theorems
        const c = Math.max(0, Math.min(1, t));
        const r = Math.round(244 + (217 - 244) * c);
        const g = Math.round(236 + (181 - 236) * c);
        const b = Math.round(218 + (184 - 218) * c);
        return `rgb(${r}, ${g}, ${b})`;
    }

    function buildPhysicsOptions(solver, springLength, physicsEnabled) {
        if (solver === 'barnesHut') {
            return {
                enabled: physicsEnabled,
                stabilization: { iterations: 180, fit: true },
                solver: 'barnesHut',
                barnesHut: {
                    gravitationalConstant: -14000,
                    centralGravity: 0.08,
                    springLength,
                    springConstant: 0.04,
                    damping: 0.14,
                    avoidOverlap: 0.85,
                },
            };
        }
        if (solver === 'repulsion') {
            return {
                enabled: physicsEnabled,
                stabilization: { iterations: 150, fit: true },
                solver: 'repulsion',
                repulsion: {
                    nodeDistance: springLength,
                    centralGravity: 0.05,
                    springLength,
                    springConstant: 0.05,
                    damping: 0.12,
                },
            };
        }
        if (solver === 'hierarchical') {
            return {
                enabled: physicsEnabled,
                stabilization: { iterations: 150, fit: true },
                solver: 'hierarchicalRepulsion',
                hierarchicalRepulsion: {
                    nodeDistance: springLength,
                    centralGravity: 0.0,
                    springLength,
                    springConstant: 0.01,
                    damping: 0.12,
                    avoidOverlap: 1,
                },
            };
        }
        return {
            enabled: physicsEnabled,
            stabilization: { iterations: 150, fit: true },
            solver: 'forceAtlas2Based',
            forceAtlas2Based: {
                gravitationalConstant: -65,
                centralGravity: 0.008,
                springLength,
                springConstant: 0.06,
                damping: 0.4,
                avoidOverlap: 1,
            },
        };
    }

    function updateGraphRuntimeOptions() {
        if (!state.network) return;
        const solver = document.getElementById('graph-layout-solver')?.value || 'forceAtlas2Based';
        const springLength = parseInt(document.getElementById('graph-spring-length')?.value || '220', 10);
        const physicsEnabled = document.getElementById('graph-physics-toggle')?.checked ?? true;
        state.network.setOptions({ physics: buildPhysicsOptions(solver, springLength, physicsEnabled) });
    }

    function applyHighlightFilter() {
        if (!state.nodesDataset || !state.edgesDataset) return;
        const term = state.search.trim().toLowerCase();
        const activeId = state.selectedId;

        const neighborIds = new Set();
        if (activeId) {
            neighborIds.add(activeId);
            state.baseEdges.forEach((e) => {
                if (e.from === activeId) neighborIds.add(e.to);
                if (e.to === activeId) neighborIds.add(e.from);
            });
        }

        const nodeUpdates = state.baseNodes.map((n) => {
            const matchesSearch = !term || n._rawLabel.toLowerCase().includes(term);
            const inFocus = !activeId || neighborIds.has(n.id);
            const dim = !matchesSearch || !inFocus;
            return {
                id: n.id,
                color: dim
                    ? { background: '#efe9da', border: '#c7baa2', highlight: n._baseColor.highlight }
                    : n._baseColor,
                font: dim ? { color: '#b5a895', size: n._fontSize } : { color: '#2a211b', size: n._fontSize },
            };
        });

        const edgeUpdates = state.baseEdges.map((e) => {
            const incident = !activeId || e.from === activeId || e.to === activeId;
            return {
                id: e.id,
                color: incident ? e._baseColor : { color: 'rgba(182, 165, 132, 0.18)', highlight: '#8b3d52' },
                width: activeId && incident ? 2.2 : e._baseWidth,
            };
        });

        state.nodesDataset.update(nodeUpdates);
        state.edgesDataset.update(edgeUpdates);
    }

    /* ------------------------------------------------------------------
     * Vis.js Graph Renderer
     * ------------------------------------------------------------------ */

    function renderGraph(data) {
        const container = document.getElementById('vis-graph-canvas');
        const emptyEl = document.getElementById('atlas-empty');
        if (!container) return;

        document.getElementById('plate-fig-label').textContent = PROJECTION_TITLES[state.projection] || PROJECTION_TITLES.all;

        const degreeMap = new Map();
        data.edges.forEach((e) => {
            degreeMap.set(e.source, (degreeMap.get(e.source) || 0) + 1);
            degreeMap.set(e.target, (degreeMap.get(e.target) || 0) + 1);
        });

        let filteredNodes = data.nodes;
        if (state.hideIsolated && data.edges.length > 0) {
            filteredNodes = data.nodes.filter((n) => (degreeMap.get(n.id) || 0) > 0);
        }

        const hiddenIso = data.nodes.length - filteredNodes.length;
        document.getElementById('plate-counts').textContent =
            `${filteredNodes.length} concepts · ${data.edges.length} edges${hiddenIso > 0 ? ` (${hiddenIso} isolated hidden)` : ''}`;

        if (!filteredNodes.length) {
            if (state.network) {
                state.network.destroy();
                state.network = null;
            }
            emptyEl.hidden = false;
            return;
        }
        emptyEl.hidden = true;

        const solver = document.getElementById('graph-layout-solver')?.value || 'forceAtlas2Based';
        const springLength = parseInt(document.getElementById('graph-spring-length')?.value || '220', 10);
        const baseNodeSize = parseInt(document.getElementById('graph-node-scale')?.value || '12', 10);
        const showNodeLabels = document.getElementById('graph-node-labels')?.checked ?? true;
        const showEdgeLabels = document.getElementById('graph-edge-labels')?.checked ?? false;
        const physicsEnabled = document.getElementById('graph-physics-toggle')?.checked ?? true;

        const depths = computeNodeDepths(filteredNodes, data.edges);
        const maxDepth = Math.max(1, ...depths.values());

        const nodeIds = new Set(filteredNodes.map((n) => n.id));
        state.baseNodes = filteredNodes.map((n) => {
            const deg = degreeMap.get(n.id) || 0;
            const t = (depths.get(n.id) || 0) / maxDepth;
            const border = PIGMENT_BY_KIND[n.kind] || PIGMENT_BY_KIND.Object;
            const fill = depthFillColor(t);
            const baseColor = {
                background: fill,
                border,
                highlight: { background: '#efe3c8', border: '#2a211b' },
                hover: { background: '#efe3c8', border: '#2a211b' },
            };
            const fontSize = Math.max(11, Math.round(baseNodeSize * 0.95));
            const label = showNodeLabels
                ? (n.label.length > 28 ? `${n.label.slice(0, 26)}…` : n.label)
                : '';
            return {
                id: n.id,
                label,
                _rawLabel: n.label,
                _baseColor: baseColor,
                _fontSize: fontSize,
                title: `${n.label} (${n.kind}${n.role ? ` / ${n.role}` : ''})\n${n.description || ''}`,
                shape: 'dot',
                size: baseNodeSize + Math.min(18, deg * 1.8),
                borderWidth: 2.2,
                color: baseColor,
                font: {
                    color: '#2a211b',
                    size: fontSize,
                    face: 'Cormorant Garamond, Georgia, serif',
                    strokeWidth: 3,
                    strokeColor: '#fbf8ef',
                },
            };
        });

        state.baseEdges = data.edges
            .filter((e) => nodeIds.has(e.source) && nodeIds.has(e.target))
            .map((e, idx) => {
                const isEquiv = e.relation === 'EQUIVALENT_TO';
                const isSpec = e.family === 'spec';
                const baseColor = isEquiv
                    ? { color: 'rgba(139, 61, 82, 0.7)', highlight: '#8b3d52' }
                    : isSpec
                        ? { color: 'rgba(77, 107, 71, 0.65)', highlight: '#4d6b47' }
                        : { color: 'rgba(110, 94, 78, 0.52)', highlight: '#2a211b' };
                return {
                    id: `e_${idx}`,
                    from: e.source,
                    to: e.target,
                    label: showEdgeLabels ? e.relation : '',
                    _baseColor: baseColor,
                    _baseWidth: 1.3,
                    arrows: isEquiv ? '' : { to: { enabled: true, scaleFactor: 0.65 } },
                    dashes: isEquiv,
                    color: baseColor,
                    width: 1.3,
                    font: {
                        color: '#5e5045',
                        size: 9.5,
                        face: 'JetBrains Mono, monospace',
                        strokeWidth: 2.5,
                        strokeColor: '#fbf8ef',
                        align: 'middle',
                    },
                };
            });

        if (state.network && state.currentSolver === solver) {
            state.nodesDataset.clear();
            state.edgesDataset.clear();
            state.nodesDataset.add(state.baseNodes);
            state.edgesDataset.add(state.baseEdges);
            updateGraphRuntimeOptions();
            applyHighlightFilter();
            return;
        }

        state.currentSolver = solver;
        if (state.network) {
            try { state.network.destroy(); } catch (_e) {}
        }

        state.nodesDataset = new vis.DataSet(state.baseNodes);
        state.edgesDataset = new vis.DataSet(state.baseEdges);

        const options = {
            interaction: {
                hover: true,
                tooltipDelay: 140,
                hideEdgesOnDrag: true,
                hideEdgesOnZoom: true,
            },
            edges: {
                smooth: { enabled: true, type: 'continuous', roundness: 0.15 },
            },
            layout: solver === 'hierarchical'
                ? {
                    hierarchical: {
                        direction: 'DU',
                        sortMethod: 'directed',
                        levelSeparation: springLength,
                        nodeSpacing: springLength,
                    },
                }
                : { improvedLayout: false },
            physics: buildPhysicsOptions(solver, springLength, physicsEnabled),
        };

        state.network = new vis.Network(
            container,
            { nodes: state.nodesDataset, edges: state.edgesDataset },
            options
        );

        state.network.on('click', (params) => {
            if (params.nodes && params.nodes.length > 0) {
                selectSpecimen(params.nodes[0]);
            } else {
                state.selectedId = null;
                applyHighlightFilter();
            }
        });

        state.network.once('stabilizationIterationsDone', () => {
            if (!state.network) return;
            state.network.fit({ animation: { duration: 550, easingFunction: 'easeInOutQuad' } });
            const currentPhysics = document.getElementById('graph-physics-toggle')?.checked ?? true;
            state.network.setOptions({ physics: { enabled: currentPhysics } });
        });

        applyHighlightFilter();
    }

    /* ------------------------------------------------------------------
     * Specimen Inspector, Note Reader, Curation Queue & Drawer
     * ------------------------------------------------------------------ */

    async function selectSpecimen(id, { focus = false } = {}) {
        state.selectedId = id;
        applyHighlightFilter();
        if (focus && state.network) {
            state.network.focus(id, {
                scale: 1.25,
                animation: { duration: 450, easingFunction: 'easeInOutQuad' },
            });
        }

        const detail = await DataSource.getConcept(id);
        if (!detail) return;
        const c = detail.concept;

        document.getElementById('insp-empty').hidden = true;
        document.getElementById('insp-body').hidden = false;
        document.getElementById('insp-id').textContent = c.id;
        document.getElementById('insp-title').textContent = c.label;
        document.getElementById('insp-desc').textContent = c.description || 'No description recorded.';

        const tagsEl = document.getElementById('insp-tags');
        const tags = [c.kind];
        if (c.role) tags.push(c.role);
        if (c.msc_code) tags.push(`MSC ${c.msc_code}`);
        tags.push(c.authority);
        tagsEl.innerHTML = tags.map((t) => `<span class="mono-badge">${escapeHtml(t)}</span>`).join('');

        const aliasesEl = document.getElementById('insp-aliases');
        aliasesEl.innerHTML = detail.aliases.length
            ? detail.aliases.map((a) => `<li><code>${escapeHtml(a.surface_key)}</code> <span class="mono-dim">(${escapeHtml(a.scope)}${a.scope_ref ? `: ${escapeHtml(a.scope_ref)}` : ''})</span></li>`).join('')
            : '<li class="mono-dim">None recorded</li>';

        const mentionsEl = document.getElementById('insp-mentions');
        mentionsEl.innerHTML = detail.mentions.length
            ? detail.mentions.map((m) => `
                <div class="evidence-card">
                    <button class="evidence-link" data-rel-path="${escapeHtml(m.rel_path)}">${escapeHtml(m.rel_path)}</button>
                    ${m.heading ? `<div class="mono-dim">${escapeHtml(m.heading)}</div>` : ''}
                    <div>${escapeHtml(m.quote || m.surface_text)}</div>
                </div>`).join('')
            : '<p class="mono-dim">No section mentions loaded.</p>';

        mentionsEl.querySelectorAll('.evidence-link').forEach((btn) => {
            btn.addEventListener('click', () => openNote(btn.dataset.relPath));
        });

        const edgesEl = document.getElementById('insp-edges');
        const allEdges = [
            ...detail.outgoing_edges.map((e) => `<li>→ <span class="mono-dim">${escapeHtml(e.relation)}</span> <button class="neighbor-btn" data-cid="${escapeHtml(e.other_id)}">${escapeHtml(e.other_label)}</button></li>`),
            ...detail.incoming_edges.map((e) => `<li>← <span class="mono-dim">${escapeHtml(e.relation)}</span> <button class="neighbor-btn" data-cid="${escapeHtml(e.other_id)}">${escapeHtml(e.other_label)}</button></li>`),
        ];
        edgesEl.innerHTML = allEdges.length ? allEdges.join('') : '<li class="mono-dim">Isolated concept</li>';
        edgesEl.querySelectorAll('.neighbor-btn').forEach((btn) => {
            btn.addEventListener('click', () => selectSpecimen(btn.dataset.cid, { focus: true }));
        });
        renderMath(document.getElementById('specimen-inspector'));
    }

    async function refreshAtlas() {
        const data = await DataSource.getGraph(state.projection, state.course, state.kind);
        state.graphData = data;
        renderGraph(data);
    }

    async function refreshHealthAndCourses() {
        const [health, coursesData, notesData] = await Promise.all([
            DataSource.getHealth(),
            DataSource.getCourses(),
            DataSource.getNotes(),
        ]);
        state.notes = notesData.notes || [];

        const prereqOk = health?.is_dag?.prereq ? 'OK' : 'CYCLES';
        document.getElementById('health-pill').textContent =
            `DAG: ${prereqOk} · ${health.nodes || 0} concepts · ${health.edges || 0} edges`;

        const courseOptions = ['<option value="">All Courses</option>']
            .concat((coursesData.courses || []).map((c) => `<option value="${escapeHtml(c.name)}">${escapeHtml(c.name)} (${c.note_count})</option>`))
            .join('');
        ['filter-course', 'notes-course-filter', 'tutor-course'].forEach((id) => {
            const el = document.getElementById(id);
            if (el) el.innerHTML = courseOptions;
        });
        renderNotesList('');
    }

    function renderNotesList(courseFilter) {
        const listEl = document.getElementById('notes-list');
        const filtered = courseFilter
            ? state.notes.filter((n) => n.course === courseFilter)
            : state.notes;
        listEl.innerHTML = filtered.length
            ? filtered.map((n) => `<li><button class="note-item-btn" data-rel="${escapeHtml(n.rel_path)}"><strong>${escapeHtml(n.title)}</strong><div class="mono-dim">${escapeHtml(n.course)}</div></button></li>`).join('')
            : '<li class="mono-dim">No notes found.</li>';
        listEl.querySelectorAll('.note-item-btn').forEach((btn) => {
            btn.addEventListener('click', () => openNote(btn.dataset.rel));
        });
    }

    async function openNote(relPath) {
        switchView('view-notes');
        const note = await DataSource.getNoteContent(relPath);
        document.getElementById('note-empty').hidden = true;
        document.getElementById('note-article').hidden = false;
        document.getElementById('note-course-tag').textContent = note.rel_path;
        document.getElementById('note-title').textContent = note.title;
        document.getElementById('note-mentions-bar').innerHTML = (note.mentions || [])
            .map((m) => `<span class="mono-badge">${escapeHtml(m.label)} (${escapeHtml(m.kind)})</span>`)
            .join('');
        const contentEl = document.getElementById('note-content');
        contentEl.innerHTML = typeof marked !== 'undefined' ? marked.parse(note.content || '') : escapeHtml(note.content || '');
        renderMath(contentEl);
    }

    async function refreshReviews() {
        if (IS_STATIC) return;
        const { items } = await DataSource.getReviews();
        const badge = document.getElementById('review-badge');
        badge.textContent = String(items.length);
        badge.hidden = items.length === 0;

        const container = document.getElementById('review-list');
        container.innerHTML = items.length
            ? items.map((item) => {
                const src = item.source_concept;
                const tgt = item.target_concept;
                const srcName = src?.label || item.payload?.new_label || item.concept_id;
                const tgtName = tgt?.label || item.payload?.existing_label || item.candidate_id;
                const srcKind = src?.kind ? ` (${src.kind})` : '';
                const tgtKind = tgt?.kind ? ` (${tgt.kind})` : '';
                const rel = item.payload?.relation || '↔';
                const quote = item.payload?.quote || '';
                const kindLabel = item.kind === 'cycle_conflict'
                    ? 'Cycle Conflict (rejected to preserve DAG)'
                    : 'Cross-Course Candidate';
                return `
                <div class="review-card">
                    <div class="mono-dim">#${item.id} · ${escapeHtml(kindLabel)}</div>
                    <div class="serif-lead" style="font-size:18px;margin-bottom:2px;">
                        ${escapeHtml(srcName)}<span class="mono-dim">${escapeHtml(srcKind)}</span>
                        <span class="mono-badge" style="margin:0 4px;">${escapeHtml(rel)}</span>
                        ${escapeHtml(tgtName)}<span class="mono-dim">${escapeHtml(tgtKind)}</span>
                    </div>
                    ${quote ? `<div class="evidence-card" style="margin-bottom:0;">“${escapeHtml(quote)}”</div>` : ''}
                    <div class="mono-dim">${escapeHtml(item.payload?.reason || item.payload?.match_reason || '')}</div>
                    <div class="review-actions">
                        ${item.kind === 'cross_course_candidate'
                            ? `<button class="btn-ink" data-rev="${item.id}" data-act="merge">Merge</button>
                               <button class="btn-outline" data-rev="${item.id}" data-act="keep_distinct">Keep Distinct</button>`
                            : `<button class="btn-outline" data-rev="${item.id}" data-act="drop_edge">Drop Existing Reverse</button>`}
                        <button class="btn-outline" data-rev="${item.id}" data-act="dismiss">Keep Existing &amp; Dismiss</button>
                    </div>
                </div>`;
            }).join('')
            : '<p class="mono-dim">Curation ledger is clean — no open review items.</p>';

        container.querySelectorAll('button[data-rev]').forEach((btn) => {
            btn.addEventListener('click', async () => {
                await DataSource.resolveReview(btn.dataset.rev, btn.dataset.act);
                await Promise.all([refreshReviews(), refreshAtlas(), refreshHealthAndCourses()]);
            });
        });
    }

    function switchView(viewId) {
        document.querySelectorAll('.workspace').forEach((el) => el.classList.toggle('active', el.id === viewId));
        document.querySelectorAll('.nav-tab').forEach((btn) => btn.classList.toggle('active', btn.dataset.view === viewId));
    }

    function wireEvents() {
        if (IS_STATIC) {
            document.querySelectorAll('[data-live-only]').forEach((el) => { el.hidden = true; });
            document.querySelectorAll('[data-static-only]').forEach((el) => { el.hidden = false; });
        }

        document.querySelectorAll('.nav-tab').forEach((btn) => {
            btn.addEventListener('click', () => switchView(btn.dataset.view));
        });

        document.querySelectorAll('.proj-btn').forEach((btn) => {
            btn.addEventListener('click', () => {
                document.querySelectorAll('.proj-btn').forEach((b) => b.classList.remove('active'));
                btn.classList.add('active');
                state.projection = btn.dataset.proj;
                refreshAtlas();
            });
        });

        document.getElementById('filter-course').addEventListener('change', (ev) => {
            state.course = ev.target.value;
            refreshAtlas();
        });
        document.getElementById('filter-kind').addEventListener('change', (ev) => {
            state.kind = ev.target.value;
            refreshAtlas();
        });
        document.getElementById('search-specimen').addEventListener('input', (ev) => {
            state.search = ev.target.value;
            applyHighlightFilter();
        });
        document.getElementById('toggle-hide-isolated').addEventListener('change', (ev) => {
            state.hideIsolated = ev.target.checked;
            renderGraph(state.graphData);
        });
        document.getElementById('btn-customize').addEventListener('click', () => {
            const bar = document.getElementById('customize-bar');
            bar.hidden = !bar.hidden;
        });

        document.getElementById('graph-layout-solver').addEventListener('change', () => {
            renderGraph(state.graphData);
        });
        document.getElementById('graph-spring-length').addEventListener('input', (ev) => {
            document.getElementById('graph-spring-val').textContent = `${ev.target.value}px`;
            updateGraphRuntimeOptions();
        });
        document.getElementById('graph-node-scale').addEventListener('input', (ev) => {
            document.getElementById('graph-node-scale-val').textContent = `${ev.target.value}px`;
            renderGraph(state.graphData);
        });
        document.getElementById('graph-node-labels').addEventListener('change', () => {
            renderGraph(state.graphData);
        });
        document.getElementById('graph-edge-labels').addEventListener('change', () => {
            renderGraph(state.graphData);
        });
        document.getElementById('graph-physics-toggle').addEventListener('change', (ev) => {
            const active = ev.target.checked;
            document.getElementById('physics-toggle-status').textContent = active ? 'Physics: Active' : 'Physics: Frozen';
            if (state.network) {
                state.network.setOptions({ physics: { enabled: active } });
            }
        });

        document.getElementById('btn-reset-zoom').addEventListener('click', () => {
            if (state.network) {
                state.network.fit({ animation: { duration: 600, easingFunction: 'easeInOutQuad' } });
            }
        });
        document.getElementById('notes-course-filter').addEventListener('change', (ev) => {
            renderNotesList(ev.target.value);
        });

        const drawer = document.getElementById('utility-drawer');
        const backdrop = document.getElementById('drawer-backdrop');
        const closeDrawer = () => { drawer.hidden = true; backdrop.hidden = true; };
        document.getElementById('btn-open-drawer')?.addEventListener('click', () => {
            drawer.hidden = false;
            backdrop.hidden = false;
        });
        document.getElementById('btn-close-drawer')?.addEventListener('click', closeDrawer);
        backdrop.addEventListener('click', closeDrawer);

        document.getElementById('tutor-form')?.addEventListener('submit', async (ev) => {
            ev.preventDefault();
            const prompt = document.getElementById('tutor-prompt').value.trim();
            if (!prompt) return;
            const course = document.getElementById('tutor-course').value || null;
            const ansEl = document.getElementById('tutor-answer');
            ansEl.hidden = false;
            ansEl.textContent = 'Synthesizing from vault and atlas...';
            const res = await fetch('/api/v1/tutor/query', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ prompt, course }),
            }).then((r) => r.json());
            ansEl.innerHTML = typeof marked !== 'undefined' ? marked.parse(res.answer || '') : escapeHtml(res.answer || '');
            renderMath(ansEl);
        });

        document.getElementById('ingest-form')?.addEventListener('submit', async (ev) => {
            ev.preventDefault();
            const fileInput = document.getElementById('ingest-file');
            const course = document.getElementById('ingest-course').value.trim();
            if (!fileInput.files.length || !course) return;
            const form = new FormData();
            form.append('file', fileInput.files[0]);
            form.append('course', course);
            const statusEl = document.getElementById('ingest-status');
            statusEl.textContent = 'Submitting PDF job...';
            const job = await fetch('/api/v1/ingest/jobs', { method: 'POST', body: form }).then((r) => r.json());
            const poll = setInterval(async () => {
                const st = await fetch(`/api/v1/ingest/jobs/${job.job_id}`).then((r) => r.json());
                statusEl.textContent = `Job ${st.job_id}: ${st.status}${st.progress?.stage ? ` (${st.progress.stage})` : ''}`;
                if (st.status === 'completed' || st.status === 'failed') {
                    clearInterval(poll);
                    await Promise.all([refreshAtlas(), refreshHealthAndCourses(), refreshReviews()]);
                }
            }, 1200);
        });
    }

    async function boot() {
        wireEvents();
        await Promise.all([refreshHealthAndCourses(), refreshAtlas(), refreshReviews()]);
    }

    document.addEventListener('DOMContentLoaded', boot);
})();
