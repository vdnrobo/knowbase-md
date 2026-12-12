import * as THREE from "three";
import { OrbitControls } from "./vendor/research/three/addons/controls/OrbitControls.js";
import { CSS2DObject, CSS2DRenderer } from "./vendor/research/three/addons/renderers/CSS2DRenderer.js";
import { Line2 } from "./vendor/research/three/addons/lines/Line2.js";
import { LineGeometry } from "./vendor/research/three/addons/lines/LineGeometry.js";
import { LineMaterial } from "./vendor/research/three/addons/lines/LineMaterial.js";
import "./vendor/research/chart.umd.min.js";

const root = document.querySelector("[data-motor-research]");
const data = JSON.parse(document.getElementById("motor-research-data").textContent);
// Older open pages can load a newer script before their HTML is refreshed.
for (const item of data.series) {
    for (const point of item.points) point.effective_pwm ??= item.mode === "INV_HIGH" ? 255 - point.pwm_duty : point.pwm_duty;
    item.points.sort((a, b) => a.effective_pwm - b.effective_pwm);
}
const series = new Map(data.series.map(item => [item.id, item]));
const palette = ["#3b82f6", "#c07814", "#0c9989", "#be4db9", "#e45748", "#7a69d1"];
const color = item => palette[data.frequencies.indexOf(item.frequency) % palette.length];
const modeNames = { FWD: "Прямой ШИМ", INV_HIGH: "Обратный ШИМ" };
const label = item => `${modeNames[item.mode]} · ${item.wheel === "L" ? "Левое (L)" : "Правое (R)"} · ${item.frequency} Гц`;
const number = value => new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 2 }).format(value);
const $ = selector => root.querySelector(selector);
const all = selector => [...root.querySelectorAll(selector)];
const state = { view: "3d", speed: "absolute", mode: "FWD", wheels: new Set(["L", "R"]), frequencies: new Set(data.frequencies), selected: [] };
const comparisonColor = id => palette[state.selected.indexOf(id) % palette.length];
const speed = point => state.speed === "absolute" ? Math.abs(point.ticks_per_sec) : point.ticks_per_sec;
const visible = () => data.series.filter(item => (state.mode === "both" || item.mode === state.mode) && state.wheels.has(item.wheel) && state.frequencies.has(item.frequency));
const defaultSeries = () => series.has("FWD:L:1000") ? "FWD:L:1000" : data.series[0].id;
const token = name => getComputedStyle(document.documentElement).getPropertyValue(`--${name}`).trim();
const tooltip = $("[data-chart-tooltip]");
let plot3d = null;
let chart = null;
let webgl = true;
let exportingPNG = false;

class MotorPlot {
    constructor(host) {
        this.host = host;
        this.renderer = new THREE.WebGLRenderer({ antialias: true, alpha: false });
        this.renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
        this.renderer.domElement.setAttribute("aria-hidden", "true");
        host.append(this.renderer.domElement);
        this.labels = new CSS2DRenderer();
        this.labels.domElement.className = "research-three-labels";
        host.append(this.labels.domElement);
        this.scene = new THREE.Scene();
        this.camera = new THREE.PerspectiveCamera(40, 1, .1, 2000);
        this.controls = new OrbitControls(this.camera, this.renderer.domElement);
        this.controls.enableDamping = false;
        this.controls.minDistance = 100;
        this.controls.maxDistance = 1000;
        this.controls.listenToKeyEvents(host);
        this.controls.addEventListener("change", () => this.render());
        this.axes = new THREE.Group();
        this.curves = new THREE.Group();
        this.scene.add(this.axes, this.curves);
        this.raycaster = new THREE.Raycaster();
        this.raycaster.params.Line2 = { threshold: 7 };
        this.raycaster.params.Points.threshold = 2;
        this.textures = new Map();
        this.pending = false;
        this.hovered = null;
        this.initialized = false;
        this.observer = new ResizeObserver(() => this.resize());
        this.observer.observe(host);
        let down = null;
        const canvas = this.renderer.domElement;
        canvas.addEventListener("pointerdown", event => { down = { x: event.clientX, y: event.clientY }; });
        canvas.addEventListener("pointerup", event => {
            if (!down || Math.hypot(event.clientX - down.x, event.clientY - down.y) > 5) return;
            const hit = this.pick(event);
            if (hit) selectCurve(hit.item.id);
            down = null;
        });
        canvas.addEventListener("pointermove", event => {
            if (event.buttons) { tooltip.hidden = true; return; }
            const hit = this.pick(event);
            this.highlight(hit?.item.id || null);
            canvas.style.cursor = hit ? "pointer" : "grab";
            if (!hit) { tooltip.hidden = true; return; }
            const p = hit.point;
            tooltip.textContent = `${label(hit.item)}\nШИМ: ${p.effective_pwm} / 255\nИсходный pwm_duty: ${p.pwm_duty}\nТики/с: ${number(p.ticks_per_sec)}\nТики: ${p.ticks} за ${p.duration_ms} мс${p.unexpected_sign ? "\nНеожиданный знак в исходном CSV" : ""}`;
            tooltip.hidden = false;
            const box = $("[data-chart-stage]").getBoundingClientRect();
            tooltip.style.left = `${Math.max(4, Math.min(event.clientX - box.left + 12, box.width - tooltip.offsetWidth - 8))}px`;
            tooltip.style.top = `${Math.max(4, Math.min(event.clientY - box.top + 12, box.height - tooltip.offsetHeight - 8))}px`;
        });
        canvas.addEventListener("pointerleave", () => { tooltip.hidden = true; this.highlight(null); });
        canvas.addEventListener("webglcontextlost", event => { event.preventDefault(); useFlatFallback(); });
        this.resize();
    }

    texture(mode) {
        if (!this.textures.has(mode)) {
            const canvas = document.createElement("canvas");
            canvas.width = canvas.height = 32;
            const ctx = canvas.getContext("2d");
            ctx.fillStyle = "white";
            ctx.beginPath();
            if (mode === "FWD") ctx.arc(16, 16, 12, 0, Math.PI * 2);
            else { ctx.moveTo(16, 2); ctx.lineTo(30, 16); ctx.lineTo(16, 30); ctx.lineTo(2, 16); ctx.closePath(); }
            ctx.fill();
            this.textures.set(mode, new THREE.CanvasTexture(canvas));
        }
        return this.textures.get(mode);
    }

    frequency(value) {
        const min = Math.log10(data.frequencies[0]);
        const max = Math.log10(data.frequencies.at(-1));
        return max === min ? 0 : 45 - 90 * (Math.log10(value) - min) / (max - min);
    }

    position(item, point) {
        return new THREE.Vector3(-65 + point.effective_pwm / 255 * 130, speed(point) / data.speed_max * 90, this.frequency(item.frequency));
    }

    clear(group) {
        for (const child of [...group.children]) {
            child.traverse(object => {
                object.geometry?.dispose();
                if (object.material) object.material.dispose();
                if (object instanceof CSS2DObject) object.element.remove();
            });
            group.remove(child);
        }
    }

    text(text, x, y, z, title = false) {
        const node = document.createElement("span");
        node.className = `research-axis-label${title ? " is-title" : ""}`;
        node.textContent = text;
        const object = new CSS2DObject(node);
        object.position.set(x, y, z);
        this.axes.add(object);
    }

    grid(a, b) {
        const geometry = new THREE.BufferGeometry().setFromPoints([new THREE.Vector3(...a), new THREE.Vector3(...b)]);
        const material = new THREE.LineBasicMaterial({ color: token("border"), transparent: true, opacity: .7 });
        this.axes.add(new THREE.Line(geometry, material));
    }

    update() {
        this.clear(this.axes);
        this.clear(this.curves);
        this.hovered = null;
        this.scene.background = new THREE.Color(token("surface"));
        for (const pwm of [0, 50, 100, 150, 200, 250]) {
            const x = -65 + pwm / 255 * 130;
            this.grid([x, 0, 45], [x, 0, -45]);
            this.text(String(pwm), x, -8, 55);
        }
        for (const f of data.frequencies) {
            const z = this.frequency(f);
            this.grid([-65, 0, z], [65, 0, z]);
            this.text(String(f), -86, 0, z);
        }
        const min = state.speed === "absolute" ? 0 : -data.speed_max;
        for (let v = min; v <= data.speed_max; v += data.speed_max / 4) {
            const y = v / data.speed_max * 90;
            this.grid([-65, y, 45], [-65, y, -45]);
            if (v !== 0) this.text(number(v), -91, y, 48);
        }
        this.grid([-65, min / data.speed_max * 90, 45], [-65, 90, 45]);
        this.text("X", 80, 0, 45, true);
        this.text("Y", -65, 0, -60, true);
        this.text("Z", -65, 103, 45, true);
        for (const item of visible()) {
            const positions = item.points.flatMap(p => this.position(item, p).toArray());
            const geometry = new LineGeometry();
            geometry.setPositions(positions);
            const material = new LineMaterial({ color: color(item), linewidth: 2.4, dashed: item.wheel === "R", dashSize: 2, gapSize: 1.4 });
            const line = new Line2(geometry, material);
            line.computeLineDistances();
            line.userData.item = item;
            this.curves.add(line);
            const dots = new THREE.BufferGeometry();
            dots.setAttribute("position", new THREE.Float32BufferAttribute(positions, 3));
            dots.setAttribute("color", new THREE.Float32BufferAttribute(item.points.flatMap(p => new THREE.Color(p.unexpected_sign ? "#d43c3c" : color(item)).toArray()), 3));
            const dotMaterial = new THREE.PointsMaterial({ vertexColors: true, size: 5.5, sizeAttenuation: false, map: this.texture(item.mode), alphaTest: .5 });
            const points = new THREE.Points(dots, dotMaterial);
            points.userData.item = item;
            this.curves.add(points);
        }
        root.dataset.visibleSeries = visible().length;
        $("[data-chart-empty]").hidden = visible().length !== 0;
        this.render();
    }

    resize() {
        const { width, height } = this.host.getBoundingClientRect();
        if (!width || !height) return;
        this.renderer.setSize(width, height, false);
        this.labels.setSize(width, height);
        const previousAspect = this.camera.aspect;
        this.camera.aspect = width / height;
        this.camera.updateProjectionMatrix();
        if (!this.initialized) { this.reset(); this.initialized = true; }
        else if (previousAspect !== this.camera.aspect) {
            const extent = state.speed === "signed" ? 230 : 180;
            const scale = Math.max(extent, 220 / this.camera.aspect) / Math.max(extent, 220 / previousAspect);
            this.camera.position.sub(this.controls.target).multiplyScalar(scale).add(this.controls.target);
            this.controls.update();
        }
        this.render();
    }

    reset() {
        const extent = state.speed === "signed" ? 230 : 180;
        const distance = Math.max(extent, 220 / (this.camera.aspect || 1)) / (2 * Math.tan(THREE.MathUtils.degToRad(20))) * 1.1;
        this.controls.target.set(0, state.speed === "signed" ? 0 : 36, 0);
        this.camera.position.copy(this.controls.target).addScaledVector(new THREE.Vector3(1.1, .8, 1.1).normalize(), distance);
        this.controls.update();
        this.render();
    }

    render() {
        if (this.pending || state.view !== "3d") return;
        this.pending = true;
        requestAnimationFrame(() => {
            this.pending = false;
            if (state.view !== "3d") return;
            this.renderer.render(this.scene, this.camera);
            this.labels.render(this.scene, this.camera);
        });
    }

    highlight(id) {
        if (id === this.hovered) return;
        this.hovered = id;
        for (const object of this.curves.children) {
            const match = object.userData.item.id === id;
            if (object.isLine2) object.material.linewidth = match ? 4 : 2.4;
            object.material.transparent = !!id;
            object.material.opacity = !id || match ? 1 : .3;
        }
        this.render();
    }

    pick(event) {
        const rect = this.renderer.domElement.getBoundingClientRect();
        const pointer = new THREE.Vector2((event.clientX - rect.left) / rect.width * 2 - 1, -(event.clientY - rect.top) / rect.height * 2 + 1);
        this.raycaster.setFromCamera(pointer, this.camera);
        const hit = this.raycaster.intersectObjects(this.curves.children, false)[0];
        if (!hit) return null;
        const item = hit.object.userData.item;
        let closest = item.points[0], distance = Infinity;
        for (const p of item.points) {
            const v = this.position(item, p).project(this.camera);
            const d = Math.hypot((v.x + 1) * rect.width / 2 - (event.clientX - rect.left), (1 - v.y) * rect.height / 2 - (event.clientY - rect.top));
            if (d < distance) { closest = p; distance = d; }
        }
        return { item, point: closest };
    }
}

function selectCurve(id) {
    if (!series.has(id)) return;
    state.selected = [id];
    state.view = "2d";
    update();
}

function selectOptions() {
    const select = $("[data-series-select]");
    select.replaceChildren(new Option(state.view === "3d" ? "Выбрать кривую…" : "Добавить кривую…", ""));
    for (const item of state.view === "3d" ? visible() : data.series) {
        if (state.view === "2d" && state.selected.includes(item.id)) continue;
        select.add(new Option(label(item), item.id));
    }
    select.disabled = state.view === "2d" && state.selected.length >= 4;
    $("[data-series-label]").textContent = state.view === "3d" ? "Срез 2D" : "Сравнение";
}

function comparison() {
    const host = $("[data-comparison]");
    host.replaceChildren();
    host.hidden = state.view !== "2d";
    for (const id of state.selected) {
        const item = series.get(id);
        const node = document.createElement("div");
        node.className = "research-series-item";
        node.style.setProperty("--series-color", comparisonColor(id));
        const text = document.createElement("span");
        text.textContent = label(item);
        const button = document.createElement("button");
        button.type = "button";
        button.title = button.ariaLabel = `Убрать ${label(item)}`;
        button.disabled = state.selected.length === 1;
        const icon = document.createElement("img");
        icon.src = "/static/icons/x.svg";
        icon.alt = "";
        icon.className = "ui-icon";
        button.append(icon);
        button.addEventListener("click", () => { state.selected = state.selected.filter(value => value !== id); update(); });
        node.append(text, button);
        host.append(node);
    }
}

function table() {
    const host = $("[data-research-table]");
    host.hidden = state.view !== "2d";
    const head = host.querySelector("thead"), body = host.querySelector("tbody");
    head.replaceChildren(); body.replaceChildren();
    if (state.view !== "2d") return;
    const row = document.createElement("tr");
    for (const name of ["ШИМ (эффективный)", ...state.selected.map(id => label(series.get(id)))]) {
        const th = document.createElement("th"); th.scope = "col"; th.textContent = name; row.append(th);
    }
    head.append(row);
    const points = state.selected.map(id => new Map(series.get(id).points.map(p => [p.effective_pwm, p])));
    const values = [...new Set(points.flatMap(map => [...map.keys()]))].sort((a, b) => a - b);
    for (const pwm of values) {
        const tr = document.createElement("tr");
        const th = document.createElement("th"); th.scope = "row"; th.textContent = pwm; tr.append(th);
        for (const map of points) {
            const td = document.createElement("td"); td.textContent = map.has(pwm) ? number(map.get(pwm).ticks_per_sec) : "—"; tr.append(td);
        }
        body.append(tr);
    }
}

function flatConfig(image = false) {
    const datasets = state.selected.map(id => {
        const item = series.get(id);
        const seriesColor = comparisonColor(id);
        return { label: label(item), data: item.points.map(p => ({ x: p.effective_pwm, y: speed(p), raw: p })),
            borderColor: seriesColor, backgroundColor: seriesColor, borderWidth: 2,
            borderDash: item.wheel === "R" ? [6, 4] : [], tension: 0,
            pointRadius: 3, pointHoverRadius: 5,
            pointBackgroundColor: item.points.map(p => p.unexpected_sign ? "#d43c3c" : seriesColor),
            pointStyle: item.points.map(p => p.unexpected_sign ? "triangle" : item.mode === "FWD" ? "circle" : "rectRot") };
    });
    const ink = image ? "#202b3d" : token("text");
    const muted = image ? "#526177" : token("muted");
    const border = image ? "#d9dee8" : token("border");
    const options = {
        responsive: !image, maintainAspectRatio: false, animation: false,
        ...(image ? { devicePixelRatio: 1, layout: { padding: 32 }, font: { size: 16 } } : {}),
        interaction: { mode: "nearest", axis: "x", intersect: false },
        plugins: {
            title: { display: image, text: "ШИМ и скорость двигателей БУБА", color: ink, font: { size: 26 }, padding: { bottom: 12 } },
            subtitle: { display: image, text: [state.speed === "absolute" ? "Модуль скорости · тики энкодера за секунду" : "Скорость с исходным знаком · тики энкодера за секунду", "Прямой ШИМ: pwm_duty; обратный ШИМ: 255 − pwm_duty"], color: muted, font: { size: 16 }, padding: { bottom: 18 } },
            legend: { display: image, position: "bottom", labels: { color: ink, padding: 24, font: { size: 16 } } },
            tooltip: { enabled: !image, callbacks: {
            label: context => `${context.dataset.label}: ${number(context.parsed.y)} тиков/с (исходное: ${number(context.raw.raw.ticks_per_sec)}; pwm_duty: ${context.raw.raw.pwm_duty})${context.raw.raw.unexpected_sign ? " · неожиданный знак" : ""}`,
            title: items => `ШИМ ${items[0]?.parsed.x} / 255`
        } } },
        scales: {
            x: { type: "linear", min: 0, max: 255, title: { display: true, text: "ШИМ (0–255)", color: ink }, ticks: { color: muted }, grid: { color: border } },
            y: { min: state.speed === "absolute" ? 0 : -data.speed_max, max: data.speed_max,
                title: { display: true, text: state.speed === "absolute" ? "Модуль скорости, тики/с" : "Скорость, тики/с", color: ink }, ticks: { color: muted }, grid: { color: border } }
        }
    };
    return { type: "line", data: { datasets }, options };
}

function flat() {
    if (state.view !== "2d") return;
    const config = flatConfig();
    if (!chart) chart = new window.Chart($("[data-flat-canvas]"), config);
    else { chart.data.datasets = config.data.datasets; chart.options = config.options; chart.update("none"); chart.resize(); }
    $("[data-flat-canvas]").ariaLabel = `Скорость от ШИМ: ${config.data.datasets.map(d => d.label).join(", ")}`;
}

async function exportPNG() {
    if (exportingPNG || state.view !== "2d" || !state.selected.length) return;
    const button = $("[data-export-png]");
    exportingPNG = true;
    button.disabled = true;
    const canvas = document.createElement("canvas");
    canvas.width = 1800;
    canvas.height = 1100;
    const filename = `motor-pwm_${state.speed}_${state.selected.map(id => id.replaceAll(":", "-")).join("__")}.png`;
    let imageChart;
    try {
        const config = flatConfig(true);
        config.plugins = [{ id: "exportBackground", beforeDraw(instance) {
            const ctx = instance.ctx;
            ctx.save();
            ctx.fillStyle = "#ffffff";
            ctx.fillRect(0, 0, instance.width, instance.height);
            ctx.restore();
        } }];
        imageChart = new window.Chart(canvas, config);
        const blob = await new Promise((resolve, reject) => canvas.toBlob(value => value ? resolve(value) : reject(new Error("PNG encoding failed")), "image/png"));
        const url = URL.createObjectURL(blob);
        const link = document.createElement("a");
        link.href = url;
        link.download = filename;
        document.body.append(link);
        link.click();
        link.remove();
        setTimeout(() => URL.revokeObjectURL(url), 60000);
        $("[data-research-status]").textContent = "PNG готов · 1800 × 1100";
    } catch (error) {
        $("[data-research-status]").textContent = "Не удалось создать PNG. Попробуйте ещё раз.";
    } finally {
        imageChart?.destroy();
        exportingPNG = false;
        button.disabled = false;
    }
}

function update() {
    tooltip.hidden = true;
    root.dataset.view = state.view;
    root.dataset.selectedCount = state.selected.length;
    all("[data-view]").forEach(button => { button.setAttribute("aria-pressed", button.dataset.view === state.view); });
    all("[data-speed]").forEach(button => { button.setAttribute("aria-pressed", button.dataset.speed === state.speed); });
    all("[data-mode]").forEach(button => { button.setAttribute("aria-pressed", button.dataset.mode === state.mode); });
    all("[data-3d-only]").forEach(node => { node.hidden = state.view !== "3d"; });
    $("[data-camera-reset]").hidden = state.view !== "3d";
    $("[data-export-png]").hidden = state.view !== "2d";
    $("[data-export-png]").disabled = exportingPNG || !state.selected.length;
    $("[data-three-stage]").hidden = state.view !== "3d";
    $("[data-flat-stage]").hidden = state.view !== "2d";
    $("[data-chart-empty]").hidden = state.view !== "3d" || visible().length !== 0;
    $("[data-research-status]").textContent = state.view === "3d" ? `${visible().length} кривых · частота: log` : `${state.selected.length} из 4 кривых`;
    selectOptions(); comparison(); table(); flat();
    if (state.view === "3d" && plot3d) { plot3d.resize(); plot3d.update(); }
}

function useFlatFallback() {
    webgl = false;
    $("[data-view='3d']").disabled = true;
    const note = $("[data-research-fallback]");
    note.hidden = false;
    note.textContent = "3D недоступен в этом браузере. Двумерные графики и исходные данные доступны.";
    if (!state.selected.length) state.selected = [defaultSeries()];
    state.view = "2d";
    update();
}

all("[data-research-controls]").forEach(node => { node.hidden = false; });
$("[data-chart-stage]").hidden = false;
$("[data-script-pending]").hidden = true;
all("[data-view]").forEach(button => button.addEventListener("click", () => {
    if (button.dataset.view === "3d" && !webgl) return;
    state.view = button.dataset.view;
    if (state.view === "2d" && !state.selected.length) state.selected = [defaultSeries()];
    update();
}));
all("[data-speed]").forEach(button => button.addEventListener("click", () => { state.speed = button.dataset.speed; update(); plot3d?.reset(); }));
all("[data-mode]").forEach(button => button.addEventListener("click", () => { state.mode = button.dataset.mode; update(); }));
all("[data-wheel],[data-frequency]").forEach(input => input.addEventListener("change", () => {
    const values = input.hasAttribute("data-wheel") ? state.wheels : state.frequencies;
    const value = input.hasAttribute("data-wheel") ? input.dataset.wheel : Number(input.dataset.frequency);
    if (input.checked) values.add(value); else values.delete(value);
    update();
}));
$("[data-series-select]").addEventListener("change", event => {
    const id = event.target.value;
    if (!id || !series.has(id)) return;
    if (state.view === "3d") selectCurve(id);
    else if (state.selected.length < 4 && !state.selected.includes(id)) { state.selected.push(id); update(); }
});
$("[data-camera-reset]").addEventListener("click", () => plot3d?.reset());
$("[data-export-png]").addEventListener("click", exportPNG);
try { plot3d = new MotorPlot($("[data-three-stage]")); }
catch (error) { useFlatFallback(); }
new MutationObserver(() => update()).observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme", "data-color-mode"] });
update();
