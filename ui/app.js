/* Comeback Helper — Botanical Herbarium Plate Frontend */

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
        prereq: 'FIG. II — PREREQUISITE & PROOF STEM DAG',
        spec: 'FIG. III — SPECIALIZATION TAXONOMY',
        equiv: 'FIG. IV — EQUIVALENCE & CHARACTERIZATION CLUSTERS',
    };

    const state = {
        projection: 'all',
        course: '',
        kind: '',
        search: '',
        selectedId: null,
        graphData: { nodes: [], edges: [], equivalence_clusters: [], stats: { nodes: 0, edges: 0 } },
        notes: [],
        zoomBehavior: null,
        svgSelection: null,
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
                const outgoing = state.graphData.edges
                    .filter((e) => e.source === id)
                    .map((e) => ({ other_id: e.target, other_label: e.target, relation: e.relation, quote: e.quote }));
                const incoming = state.graphData.edges
                    .filter((e) => e.target === id)
                    .map((e) => ({ other_id: e.source, other_label: e.source, relation: e.relation, quote: e.quote }));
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
     * Botanical SVG Diagram Renderer (D3 v7)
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

    function computeStemDepths(nodes, edges) {
        const depth = new Map(nodes.map((n) => [n.id, 0]));
        const adj = new Map(nodes.map((n) => [n.id, []]));
        edges.forEach((e) => {
            if (adj.has(e.target)) adj.get(e.target).push(e.source);
        });
        for (let iter = 0; iter < nodes.length; iter++) {
            let changed = false;
            edges.forEach((e) => {
                const dSrc = depth.get(e.source) ?? 0;
                const dTgt = depth.get(e.target) ?? 0;
                if (dSrc <= dTgt) {
                    depth.set(e.source, dTgt + 1);
                    changed = true;
                }
            });
            if (!changed) break;
        }
        return depth;
    }

    function drawBotanicalGlyph(group, kind) {
        const color = PIGMENT_BY_KIND[kind] || PIGMENT_BY_KIND.Object;
        if (kind === 'Statement') {
            group.append('circle').attr('r', 12).attr('fill', '#fbf8ef').attr('stroke', color).attr('stroke-width', 1.6);
            group.append('circle').attr('r', 6).attr('fill', color).attr('fill-opacity', 0.85);
            [0, 90, 180, 270].forEach((deg) => {
                const rad = (deg * Math.PI) / 180;
                group.append('line')
                    .attr('x1', Math.cos(rad) * 9).attr('y1', Math.sin(rad) * 9)
                    .attr('x2', Math.cos(rad) * 14.5).attr('y2', Math.sin(rad) * 14.5)
                    .attr('stroke', color).attr('stroke-width', 1.1);
            });
        } else if (kind === 'Definition') {
            group.append('path')
                .attr('d', 'M0,-12 C8,-6 8,6 0,12 C-8,6 -8,-6 0,-12 Z')
                .attr('fill', color).attr('fill-opacity', 0.18)
                .attr('stroke', color).attr('stroke-width', 1.6);
            group.append('line').attr('x1', 0).attr('y1', -9).attr('x2', 0).attr('y2', 9).attr('stroke', color).attr('stroke-width', 1);
        } else if (kind === 'Proof') {
            group.append('rect')
                .attr('x', -8).attr('y', -8).attr('width', 16).attr('height', 16)
                .attr('fill', color).attr('fill-opacity', 0.18).attr('stroke', color).attr('stroke-width', 1.5);
        } else if (kind === 'Method') {
            group.append('polygon')
                .attr('points', '0,-11 10,-5 10,5 0,11 -10,5 -10,-5')
                .attr('fill', color).attr('fill-opacity', 0.18).attr('stroke', color).attr('stroke-width', 1.5);
        } else if (kind === 'Formula') {
            group.append('rect')
                .attr('x', -11).attr('y', -7).attr('width', 22).attr('height', 14).attr('rx', 6)
                .attr('fill', color).attr('fill-opacity', 0.18).attr('stroke', color).attr('stroke-width', 1.5);
        } else if (kind === 'Example') {
            group.append('circle')
                .attr('r', 9).attr('fill', '#fbf8ef').attr('stroke', color).attr('stroke-width', 1.5).attr('stroke-dasharray', '3 2');
        } else {
            group.append('circle').attr('r', 9).attr('fill', '#fbf8ef').attr('stroke', color).attr('stroke-width', 1.6);
            group.append('circle').attr('r', 3.2).attr('fill', color);
        }
    }

    function renderBotanicalPlate(data) {
        const container = document.getElementById('plate-container');
        const svg = d3.select('#atlas-svg');
        svg.selectAll('*').remove();

        const emptyEl = document.getElementById('atlas-empty');
        document.getElementById('plate-fig-label').textContent = PROJECTION_TITLES[state.projection] || PROJECTION_TITLES.all;
        document.getElementById('plate-counts').textContent = `${data.nodes.length} specimens · ${data.edges.length} stems`;

        if (!data.nodes.length) {
            emptyEl.hidden = false;
            return;
        }
        emptyEl.hidden = true;

        const width = container.clientWidth || 820;
        const height = container.clientHeight || 540;
        const defs = svg.append('defs');

        defs.append('marker')
            .attr('id', 'stem-arrow')
            .attr('viewBox', '0 -4 8 8')
            .attr('refX', 17)
            .attr('refY', 0)
            .attr('markerWidth', 6)
            .attr('markerHeight', 6)
            .attr('orient', 'auto')
            .append('path')
            .attr('d', 'M0,-3.5 L8,0 L0,3.5 Z')
            .attr('fill', '#6e5e4e');

        const root = svg.append('g').attr('class', 'plate-viewport');
        const zoom = d3.zoom().scaleExtent([0.25, 3]).on('zoom', (ev) => {
            root.attr('transform', ev.transform);
        });
        svg.call(zoom);
        state.zoomBehavior = zoom;
        state.svgSelection = svg;

        const nodes = data.nodes.map((n) => ({ ...n }));
        const nodeById = new Map(nodes.map((n) => [n.id, n]));
        const links = data.edges
            .filter((e) => nodeById.has(e.source) && nodeById.has(e.target))
            .map((e) => ({ ...e, sourceNode: nodeById.get(e.source), targetNode: nodeById.get(e.target) }));

        const isTreeLayout = state.projection === 'prereq' || state.projection === 'spec';
        if (isTreeLayout) {
            const depths = computeStemDepths(nodes, links);
            const layers = new Map();
            let maxD = 0;
            nodes.forEach((n) => {
                const d = depths.get(n.id) || 0;
                maxD = Math.max(maxD, d);
                if (!layers.has(d)) layers.set(d, []);
                layers.get(d).push(n);
            });
            const usableH = Math.max(260, height - 130);
            const usableW = Math.max(360, width - 140);
            layers.forEach((layerNodes, d) => {
                const y = height - 65 - (maxD === 0 ? usableH * 0.5 : (d / maxD) * usableH);
                layerNodes.forEach((n, idx) => {
                    n.x = 70 + ((idx + 1) / (layerNodes.length + 1)) * usableW;
                    n.y = y;
                });
            });
        } else {
            const sim = d3.forceSimulation(nodes)
                .force('link', d3.forceLink(links).id((d) => d.id).distance(115).strength(0.55))
                .force('charge', d3.forceManyBody().strength(-320))
                .force('center', d3.forceCenter(width / 2, height / 2))
                .force('collision', d3.forceCollide().radius(36))
                .stop();
            for (let i = 0; i < 220; i++) sim.tick();
        }

        // Curved botanical stems
        const linkLayer = root.append('g');
        linkLayer.selectAll('path')
            .data(links)
            .join('path')
            .attr('class', (d) => `stem-edge ${d.family || ''}`)
            .attr('marker-end', (d) => (d.relation === 'EQUIVALENT_TO' ? null : 'url(#stem-arrow)'))
            .attr('d', (d) => {
                const sx = d.sourceNode.x;
                const sy = d.sourceNode.y;
                const tx = d.targetNode.x;
                const ty = d.targetNode.y;
                const mx = (sx + tx) / 2;
                const my = (sy + ty) / 2;
                const dx = tx - sx;
                const dy = ty - sy;
                const bend = 0.16;
                const cx = mx - dy * bend;
                const cy = my + dx * bend;
                return `M${sx},${sy} Q${cx},${cy} ${tx},${ty}`;
            });

        // Specimen nodes
        const term = state.search.trim().toLowerCase();
        const nodeLayer = root.append('g');
        const nodeGroups = nodeLayer.selectAll('g')
            .data(nodes)
            .join('g')
            .attr('class', (d) => {
                const match = !term || d.label.toLowerCase().includes(term);
                return `specimen-node${match ? '' : ' dimmed'}`;
            })
            .attr('transform', (d) => `translate(${d.x},${d.y})`)
            .on('click', (_ev, d) => selectSpecimen(d.id));

        nodeGroups.each(function (d) {
            drawBotanicalGlyph(d3.select(this), d.kind);
        });

        nodeGroups.append('text')
            .attr('class', 'specimen-label')
            .attr('y', 23)
            .attr('text-anchor', 'middle')
            .text((d) => (d.label.length > 26 ? `${d.label.slice(0, 24)}…` : d.label));
    }

    /* ------------------------------------------------------------------
     * Specimen Inspector, Note Reader, Curation Queue & Drawer
     * ------------------------------------------------------------------ */

    async function selectSpecimen(id) {
        state.selectedId = id;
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
            ...detail.outgoing_edges.map((e) => `<li>→ <strong>${escapeHtml(e.relation)}</strong> ${escapeHtml(e.other_label)}</li>`),
            ...detail.incoming_edges.map((e) => `<li>← <strong>${escapeHtml(e.relation)}</strong> ${escapeHtml(e.other_label)}</li>`),
        ];
        edgesEl.innerHTML = allEdges.length ? allEdges.join('') : '<li class="mono-dim">Isolated specimen</li>';
        renderMath(document.getElementById('specimen-inspector'));
    }

    async function refreshAtlas() {
        const data = await DataSource.getGraph(state.projection, state.course, state.kind);
        state.graphData = data;
        renderBotanicalPlate(data);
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
            `DAG: ${prereqOk} · ${health.nodes || 0} specimens`;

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
            ? items.map((item) => `
                <div class="review-card">
                    <div class="mono-dim">#${item.id} · ${escapeHtml(item.kind)}</div>
                    <div><strong>${escapeHtml(item.payload?.new_label || item.concept_id)}</strong> ↔ <strong>${escapeHtml(item.payload?.existing_label || item.candidate_id)}</strong></div>
                    <div class="mono-dim">${escapeHtml(item.payload?.reason || item.payload?.match_reason || '')}</div>
                    <div class="review-actions">
                        ${item.kind === 'cross_course_candidate'
                            ? `<button class="btn-ink" data-rev="${item.id}" data-act="merge">Merge</button>
                               <button class="btn-outline" data-rev="${item.id}" data-act="keep_distinct">Keep Distinct</button>`
                            : `<button class="btn-outline" data-rev="${item.id}" data-act="drop_edge">Drop Edge</button>`}
                        <button class="btn-outline" data-rev="${item.id}" data-act="dismiss">Dismiss</button>
                    </div>
                </div>`).join('')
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
            renderBotanicalPlate(state.graphData);
        });
        document.getElementById('btn-reset-zoom').addEventListener('click', () => {
            if (state.svgSelection && state.zoomBehavior) {
                state.svgSelection.transition().duration(250).call(state.zoomBehavior.transform, d3.zoomIdentity);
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
