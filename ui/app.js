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

    const CLUSTER_TINTS = [
        '#8b3d52',
        '#4d6b47',
        '#466370',
        '#9e7335',
        '#a85548',
        '#6e5c78',
    ];

    const ROMAN = ['I', 'II', 'III', 'IV', 'V', 'VI', 'VII', 'VIII', 'IX', 'X', 'XI', 'XII'];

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
        hideIsolated: true,
        showClusterHalos: true,
        layoutMode: 'auto',
        spacing: 1.6,
        stemLength: 135,
        labelMode: 'auto',
        edgeLabelMode: 'focus',
        selectedId: null,
        graphData: { nodes: [], edges: [], equivalence_clusters: [], stats: { nodes: 0, edges: 0 } },
        notes: [],
        zoomBehavior: null,
        svgSelection: null,
        renderedNodes: [],
        renderedLinks: [],
        nodeById: new Map(),
        adjMap: new Map(),
        zoomScale: 1,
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

    function computeConnectedComponents(nodes, links) {
        const adj = new Map(nodes.map((n) => [n.id, new Set()]));
        links.forEach((l) => {
            adj.get(l.sourceNode.id)?.add(l.targetNode.id);
            adj.get(l.targetNode.id)?.add(l.sourceNode.id);
        });
        const visited = new Set();
        const comps = [];
        nodes.forEach((n) => {
            if (visited.has(n.id)) return;
            const comp = [];
            const queue = [n.id];
            visited.add(n.id);
            while (queue.length) {
                const cur = queue.shift();
                comp.push(cur);
                (adj.get(cur) || []).forEach((nxt) => {
                    if (!visited.has(nxt)) {
                        visited.add(nxt);
                        queue.push(nxt);
                    }
                });
            }
            comps.push(comp);
        });
        comps.sort((a, b) => b.length - a.length);
        return { comps, adj };
    }

    function computeStemDepths(nodes, edges) {
        const depth = new Map(nodes.map((n) => [n.id, 0]));
        for (let iter = 0; iter < Math.min(nodes.length, 40); iter++) {
            let changed = false;
            edges.forEach((e) => {
                const dSrc = depth.get(e.sourceNode.id) ?? 0;
                const dTgt = depth.get(e.targetNode.id) ?? 0;
                if (dSrc <= dTgt) {
                    depth.set(e.sourceNode.id, dTgt + 1);
                    changed = true;
                }
            });
            if (!changed) break;
        }
        return depth;
    }

    function drawBotanicalGlyph(group, kind, degree) {
        const color = PIGMENT_BY_KIND[kind] || PIGMENT_BY_KIND.Object;
        const scale = Math.min(1.55, 0.92 + Math.sqrt(degree || 0) * 0.16);
        const g = group.append('g').attr('transform', `scale(${scale.toFixed(2)})`);

        if (kind === 'Statement') {
            if (degree >= 4) {
                // Hellebore 5-petal halo for major theorems
                for (let i = 0; i < 5; i++) {
                    const angle = i * 72 - 90;
                    g.append('ellipse')
                        .attr('cx', 0).attr('cy', -9)
                        .attr('rx', 4.5).attr('ry', 7.5)
                        .attr('transform', `rotate(${angle})`)
                        .attr('fill', color).attr('fill-opacity', 0.14)
                        .attr('stroke', color).attr('stroke-width', 0.9);
                }
            }
            g.append('circle').attr('r', 10.5).attr('fill', '#fbf8ef').attr('stroke', color).attr('stroke-width', 1.6);
            g.append('circle').attr('r', 5.2).attr('fill', color).attr('fill-opacity', 0.85);
            [0, 90, 180, 270].forEach((deg) => {
                const rad = (deg * Math.PI) / 180;
                g.append('line')
                    .attr('x1', Math.cos(rad) * 8).attr('y1', Math.sin(rad) * 8)
                    .attr('x2', Math.cos(rad) * 13).attr('y2', Math.sin(rad) * 13)
                    .attr('stroke', color).attr('stroke-width', 1.1);
            });
        } else if (kind === 'Definition') {
            g.append('path')
                .attr('d', 'M0,-12 C8,-6 8,6 0,12 C-8,6 -8,-6 0,-12 Z')
                .attr('fill', color).attr('fill-opacity', 0.2)
                .attr('stroke', color).attr('stroke-width', 1.6);
            g.append('line').attr('x1', 0).attr('y1', -9).attr('x2', 0).attr('y2', 9).attr('stroke', color).attr('stroke-width', 1);
        } else if (kind === 'Proof') {
            g.append('rect')
                .attr('x', -8).attr('y', -8).attr('width', 16).attr('height', 16)
                .attr('fill', color).attr('fill-opacity', 0.18).attr('stroke', color).attr('stroke-width', 1.5);
        } else if (kind === 'Method') {
            g.append('polygon')
                .attr('points', '0,-11 9.5,-5 9.5,5 0,11 -9.5,5 -9.5,-5')
                .attr('fill', color).attr('fill-opacity', 0.18).attr('stroke', color).attr('stroke-width', 1.5);
        } else if (kind === 'Formula') {
            g.append('rect')
                .attr('x', -11).attr('y', -7).attr('width', 22).attr('height', 14).attr('rx', 6)
                .attr('fill', color).attr('fill-opacity', 0.18).attr('stroke', color).attr('stroke-width', 1.5);
        } else if (kind === 'Example') {
            g.append('circle')
                .attr('r', 8.5).attr('fill', '#fbf8ef').attr('stroke', color).attr('stroke-width', 1.5).attr('stroke-dasharray', '3 2');
        } else {
            g.append('circle').attr('r', 9).attr('fill', '#fbf8ef').attr('stroke', color).attr('stroke-width', 1.6);
            g.append('circle').attr('r', 3.4).attr('fill', color);
        }
    }

    function stemPath(d) {
        const sx = d.sourceNode.x;
        const sy = d.sourceNode.y;
        const tx = d.targetNode.x;
        const ty = d.targetNode.y;
        const mx = (sx + tx) / 2;
        const my = (sy + ty) / 2;
        const dx = tx - sx;
        const dy = ty - sy;
        const bend = 0.16;
        return `M${sx},${sy} Q${mx - dy * bend},${my + dx * bend} ${tx},${ty}`;
    }

    function stemMidpoint(d) {
        const sx = d.sourceNode.x;
        const sy = d.sourceNode.y;
        const tx = d.targetNode.x;
        const ty = d.targetNode.y;
        const mx = (sx + tx) / 2;
        const my = (sy + ty) / 2;
        const dx = tx - sx;
        const dy = ty - sy;
        return { x: mx - dy * 0.08, y: my + dx * 0.08 };
    }

    function hullPath(points, pad = 28) {
        if (!points.length) return '';
        let expanded = [];
        points.forEach(([x, y]) => {
            expanded.push([x - pad, y - pad], [x + pad, y - pad], [x + pad, y + pad], [x - pad, y + pad]);
        });
        const hull = d3.polygonHull(expanded);
        if (!hull) return '';
        return d3.line().curve(d3.curveCatmullRomClosed.alpha(0.65))(hull);
    }

    function fitToPlate(animate = true) {
        const nodes = state.renderedNodes;
        if (!nodes.length || !state.svgSelection || !state.zoomBehavior) return;
        const container = document.getElementById('plate-container');
        const width = container.clientWidth || 820;
        const height = container.clientHeight || 540;
        const xs = nodes.map((n) => n.x);
        const ys = nodes.map((n) => n.y);
        const minX = Math.min(...xs) - 70;
        const maxX = Math.max(...xs) + 70;
        const minY = Math.min(...ys) - 70;
        const maxY = Math.max(...ys) + 70;
        const spanW = Math.max(120, maxX - minX);
        const spanH = Math.max(120, maxY - minY);
        const scale = Math.min(1.35, Math.max(0.22, Math.min(width / spanW, height / spanH) * 0.88));
        const tx = width / 2 - ((minX + maxX) / 2) * scale;
        const ty = height / 2 - ((minY + maxY) / 2) * scale;
        const transform = d3.zoomIdentity.translate(tx, ty).scale(scale);
        if (animate) {
            state.svgSelection.transition().duration(320).call(state.zoomBehavior.transform, transform);
        } else {
            state.svgSelection.call(state.zoomBehavior.transform, transform);
        }
    }

    function panToSpecimen(id) {
        const node = state.nodeById.get(id);
        if (!node || !state.svgSelection || !state.zoomBehavior) return;
        const container = document.getElementById('plate-container');
        const width = container.clientWidth || 820;
        const height = container.clientHeight || 540;
        const scale = Math.max(state.zoomScale, 1.35);
        const transform = d3.zoomIdentity.translate(width / 2 - node.x * scale, height / 2 - node.y * scale).scale(scale);
        state.svgSelection.transition().duration(350).call(state.zoomBehavior.transform, transform);
    }

    function applyFocusHighlight(focusId) {
        const svg = state.svgSelection;
        if (!svg) return;
        const term = state.search.trim().toLowerCase();
        const activeId = focusId || state.selectedId;
        const neighbors = activeId ? (state.adjMap.get(activeId) || new Set()) : null;

        svg.selectAll('.specimen-node').each(function (d) {
            const el = d3.select(this);
            const isSelected = d.id === state.selectedId;
            const isFocused = activeId && (d.id === activeId || neighbors.has(d.id));
            const matchesSearch = !term || d.label.toLowerCase().includes(term);
            const dimmed = (activeId && !isFocused) || (term && !matchesSearch);
            el.classed('selected', isSelected)
              .classed('focused', Boolean(isFocused))
              .classed('dimmed', Boolean(dimmed));
        });

        svg.selectAll('.stem-edge').each(function (d) {
            const el = d3.select(this);
            const incident = activeId && (d.sourceNode.id === activeId || d.targetNode.id === activeId);
            el.classed('focused', Boolean(incident))
              .classed('dimmed', Boolean(activeId && !incident));
        });

        svg.selectAll('.stem-label').classed('visible', (d) => {
            if (state.edgeLabelMode === 'hidden') return false;
            if (state.edgeLabelMode === 'always') return true;
            return Boolean(activeId && (d.sourceNode.id === activeId || d.targetNode.id === activeId));
        });
    }

    function renderBotanicalPlate(data) {
        const container = document.getElementById('plate-container');
        const svg = d3.select('#atlas-svg');
        svg.selectAll('*').remove();

        const tooltip = document.getElementById('plate-tooltip');
        const emptyEl = document.getElementById('atlas-empty');
        document.getElementById('plate-fig-label').textContent = PROJECTION_TITLES[state.projection] || PROJECTION_TITLES.all;

        // Compute degree across current edges before optional isolate filtering.
        const rawDegree = new Map();
        data.edges.forEach((e) => {
            rawDegree.set(e.source, (rawDegree.get(e.source) || 0) + 1);
            rawDegree.set(e.target, (rawDegree.get(e.target) || 0) + 1);
        });

        let filteredNodes = data.nodes;
        if (state.hideIsolated && data.edges.length > 0) {
            filteredNodes = data.nodes.filter((n) => (rawDegree.get(n.id) || 0) > 0);
        }

        const totalAll = data.nodes.length;
        const hiddenIso = totalAll - filteredNodes.length;
        document.getElementById('plate-counts').textContent =
            `${filteredNodes.length} specimens · ${data.edges.length} stems${hiddenIso > 0 ? ` (${hiddenIso} isolated hidden)` : ''}`;

        if (!filteredNodes.length) {
            state.renderedNodes = [];
            state.renderedLinks = [];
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
            .attr('refX', 18)
            .attr('refY', 0)
            .attr('markerWidth', 5.5)
            .attr('markerHeight', 5.5)
            .attr('orient', 'auto')
            .append('path')
            .attr('d', 'M0,-3.5 L8,0 L0,3.5 Z')
            .attr('fill', '#6e5e4e');

        const root = svg.append('g').attr('class', 'plate-viewport');
        const zoom = d3.zoom().scaleExtent([0.18, 3.2]).on('zoom', (ev) => {
            state.zoomScale = ev.transform.k;
            root.attr('transform', ev.transform);
            root.selectAll('.specimen-label.quiet')
                .style('opacity', ev.transform.k >= 1.15 ? 0.92 : null);
        });
        svg.call(zoom);
        svg.on('click', (ev) => {
            if (ev.target.id === 'atlas-svg') {
                state.selectedId = null;
                applyFocusHighlight(null);
            }
        });
        state.zoomBehavior = zoom;
        state.svgSelection = svg;

        const nodes = filteredNodes.map((n) => ({ ...n, degree: rawDegree.get(n.id) || 0 }));
        const nodeById = new Map(nodes.map((n) => [n.id, n]));
        const links = data.edges
            .filter((e) => nodeById.has(e.source) && nodeById.has(e.target))
            .map((e) => ({ ...e, sourceNode: nodeById.get(e.source), targetNode: nodeById.get(e.target) }));

        const { comps, adj } = computeConnectedComponents(nodes, links);
        state.nodeById = nodeById;
        state.adjMap = adj;
        state.renderedNodes = nodes;
        state.renderedLinks = links;

        const isTreeLayout = state.layoutMode === 'tree' ||
            (state.layoutMode === 'auto' && (state.projection === 'prereq' || state.projection === 'spec'));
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
            const rowGap = Math.round(95 * state.spacing);
            const colGap = Math.round(105 * state.spacing);
            layers.forEach((layerNodes, d) => {
                layerNodes.sort((a, b) => b.degree - a.degree || a.label.localeCompare(b.label));
                const y = (maxD - d) * rowGap;
                const rowWidth = (layerNodes.length - 1) * colGap;
                layerNodes.forEach((n, idx) => {
                    n.x = -rowWidth / 2 + idx * colGap;
                    n.y = y;
                });
            });
        } else {
            // Cluster-aware radial seeding with generous botanical spacing.
            const compCount = Math.max(1, comps.length);
            comps.forEach((compIds, ci) => {
                const angle = (ci / compCount) * Math.PI * 2;
                const radius = ci === 0 ? 0 : (340 + Math.sqrt(ci) * 190) * state.spacing;
                const cx = Math.cos(angle) * radius;
                const cy = Math.sin(angle) * radius;
                compIds.forEach((id, idx) => {
                    const n = nodeById.get(id);
                    const subA = (idx / Math.max(1, compIds.length)) * Math.PI * 2;
                    const subR = (45 + Math.sqrt(idx) * 38) * state.spacing;
                    n.x = cx + Math.cos(subA) * subR;
                    n.y = cy + Math.sin(subA) * subR;
                });
            });

            const sim = d3.forceSimulation(nodes)
                .force('link', d3.forceLink(links).id((d) => d.id).distance(state.stemLength).strength(0.65))
                .force('charge', d3.forceManyBody().strength(-420 * state.spacing).distanceMax(520 * state.spacing))
                .force('collision', d3.forceCollide().radius((d) => (30 + Math.sqrt(d.degree) * 5) * state.spacing))
                .stop();
            for (let i = 0; i < 260; i++) sim.tick();
        }

        // 1. Cluster Watercolor Halos
        const haloLayer = root.append('g').attr('class', 'halo-layer');
        const clusterGroups = state.projection === 'equiv' && data.equivalence_clusters?.length
            ? data.equivalence_clusters.filter((c) => c.some((id) => nodeById.has(id)))
            : comps.filter((c) => c.length >= 3);

        function redrawHalos() {
            haloLayer.selectAll('*').remove();
            if (!state.showClusterHalos) return;
            clusterGroups.slice(0, 12).forEach((compIds, idx) => {
                const pts = compIds
                    .map((id) => nodeById.get(id))
                    .filter(Boolean)
                    .map((n) => [n.x, n.y]);
                if (pts.length < 2) return;
                const tint = CLUSTER_TINTS[idx % CLUSTER_TINTS.length];
                haloLayer.append('path')
                    .attr('class', 'cluster-hull')
                    .attr('fill', tint)
                    .attr('stroke', tint)
                    .attr('d', hullPath(pts, 32));
                const minY = Math.min(...pts.map((p) => p[1])) - 38;
                const avgX = pts.reduce((acc, p) => acc + p[0], 0) / pts.length;
                const label = `Cluster ${ROMAN[idx] || (idx + 1)} (${pts.length})`;
                haloLayer.append('text')
                    .attr('class', 'cluster-caption')
                    .attr('x', avgX)
                    .attr('y', minY)
                    .attr('text-anchor', 'middle')
                    .text(label);
            });
        }
        redrawHalos();

        // 2. Curved Botanical Stems & Relation Labels
        const linkLayer = root.append('g');
        const linkPaths = linkLayer.selectAll('path')
            .data(links)
            .join('path')
            .attr('class', (d) => `stem-edge ${d.family || ''}`)
            .attr('marker-end', (d) => (d.relation === 'EQUIVALENT_TO' ? null : 'url(#stem-arrow)'))
            .attr('d', stemPath);

        const linkLabels = linkLayer.selectAll('text')
            .data(links)
            .join('text')
            .attr('class', 'stem-label')
            .attr('text-anchor', 'middle')
            .attr('x', (d) => stemMidpoint(d).x)
            .attr('y', (d) => stemMidpoint(d).y)
            .text((d) => d.relation);

        // 3. Specimen Nodes
        const quietThreshold = state.labelMode === 'all'
            ? 0
            : state.labelMode === 'focus'
                ? Infinity
                : (nodes.length > 40 ? 3 : 0);
        const nodeLayer = root.append('g');
        const drag = d3.drag()
            .on('drag', function (ev, d) {
                d.x = ev.x;
                d.y = ev.y;
                d3.select(this).attr('transform', `translate(${d.x},${d.y})`);
                linkPaths.attr('d', stemPath);
                linkLabels
                    .attr('x', (l) => stemMidpoint(l).x)
                    .attr('y', (l) => stemMidpoint(l).y);
                redrawHalos();
            });

        const nodeGroups = nodeLayer.selectAll('g')
            .data(nodes)
            .join('g')
            .attr('class', 'specimen-node')
            .attr('transform', (d) => `translate(${d.x},${d.y})`)
            .call(drag)
            .on('mouseenter', (ev, d) => {
                applyFocusHighlight(d.id);
                const rect = container.getBoundingClientRect();
                tooltip.innerHTML = `
                    <div class="tt-title">${escapeHtml(d.label)}</div>
                    <div class="tt-meta">${escapeHtml(d.kind)}${d.role ? ` · ${escapeHtml(d.role)}` : ''}${d.msc_code ? ` · MSC ${escapeHtml(d.msc_code)}` : ''} · ${d.degree} stems</div>
                    <div>${escapeHtml((d.description || '').slice(0, 140))}</div>
                `;
                tooltip.hidden = false;
                tooltip.style.left = `${Math.min(rect.width - 275, Math.max(12, ev.clientX - rect.left + 14))}px`;
                tooltip.style.top = `${Math.min(rect.height - 110, Math.max(36, ev.clientY - rect.top - 10))}px`;
            })
            .on('mouseleave', () => {
                tooltip.hidden = true;
                applyFocusHighlight(null);
            })
            .on('click', (ev, d) => {
                ev.stopPropagation();
                selectSpecimen(d.id);
            });

        nodeGroups.each(function (d) {
            drawBotanicalGlyph(d3.select(this), d.kind, d.degree);
        });

        nodeGroups.append('text')
            .attr('class', (d) => `specimen-label${d.degree < quietThreshold ? ' quiet' : ''}`)
            .attr('y', (d) => 21 + Math.min(6, Math.sqrt(d.degree) * 2))
            .attr('text-anchor', 'middle')
            .text((d) => (d.label.length > 26 ? `${d.label.slice(0, 24)}…` : d.label));

        fitToPlate(false);
        applyFocusHighlight(null);
    }

    /* ------------------------------------------------------------------
     * Specimen Inspector, Note Reader, Curation Queue & Drawer
     * ------------------------------------------------------------------ */

    async function selectSpecimen(id, { pan = false } = {}) {
        state.selectedId = id;
        applyFocusHighlight(id);
        if (pan) panToSpecimen(id);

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
        edgesEl.innerHTML = allEdges.length ? allEdges.join('') : '<li class="mono-dim">Isolated specimen</li>';
        edgesEl.querySelectorAll('.neighbor-btn').forEach((btn) => {
            btn.addEventListener('click', () => selectSpecimen(btn.dataset.cid, { pan: true }));
        });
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
            `DAG: ${prereqOk} · ${health.nodes || 0} specimens · ${health.edges || 0} stems`;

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
            applyFocusHighlight(null);
        });
        document.getElementById('toggle-hide-isolated').addEventListener('change', (ev) => {
            state.hideIsolated = ev.target.checked;
            renderBotanicalPlate(state.graphData);
        });
        document.getElementById('toggle-cluster-halos').addEventListener('change', (ev) => {
            state.showClusterHalos = ev.target.checked;
            renderBotanicalPlate(state.graphData);
        });
        document.getElementById('btn-customize').addEventListener('click', () => {
            const bar = document.getElementById('customize-bar');
            bar.hidden = !bar.hidden;
        });
        document.getElementById('ctrl-layout').addEventListener('change', (ev) => {
            state.layoutMode = ev.target.value;
            renderBotanicalPlate(state.graphData);
        });
        document.getElementById('ctrl-spacing').addEventListener('input', (ev) => {
            state.spacing = parseFloat(ev.target.value);
            document.getElementById('val-spacing').textContent = `${state.spacing.toFixed(1)}x`;
            renderBotanicalPlate(state.graphData);
        });
        document.getElementById('ctrl-stem').addEventListener('input', (ev) => {
            state.stemLength = parseInt(ev.target.value, 10);
            document.getElementById('val-stem').textContent = String(state.stemLength);
            renderBotanicalPlate(state.graphData);
        });
        document.getElementById('ctrl-labels').addEventListener('change', (ev) => {
            state.labelMode = ev.target.value;
            renderBotanicalPlate(state.graphData);
        });
        document.getElementById('ctrl-edge-labels').addEventListener('change', (ev) => {
            state.edgeLabelMode = ev.target.value;
            applyFocusHighlight(null);
        });
        document.getElementById('btn-reset-zoom').addEventListener('click', () => fitToPlate(true));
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
