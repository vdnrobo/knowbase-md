/** Standalone local STEP renderer; the parent supplies its panel and OCCT assets.
 * OCCT runs in /editor/booba.js?worker=1, never on the editor's main thread.
 * Prefer a CSP-safe OCCT build (-sDYNAMIC_EXECUTION=0). The current vendor uses
 * Function constructors: it needs 'unsafe-eval' on that worker RESPONSE only,
 * not on the editor document. Both require 'wasm-unsafe-eval' for WASM itself.
 * orientation is [x, y, z] Euler angles in radians (XYZ order).
 * Result: {blob, dataUrl, dimensions: {width,height,x,y,z}, meshes: number}.
 * Pass dimensions/meshes and PNG to BoobaManager.cache_preview. No source writes.
 */
import * as THREE from "/site-static/vendor/research/three/three.module.js";

export const RENDERER_VERSION = "booba-occt-four-view-v1";
const WIDTH = 1024;
const HEIGHT = 768;
const IMPORT_TIMEOUT_MS = 60000;
let occtPromise;

function importError(error) {
  const message = error?.message || String(error);
  if (error?.name === "EvalError" || /unsafe-eval|content security policy/i.test(message)) {
    return new Error("OCCT JavaScript bindings are blocked by CSP. Supply an OCCT build with " +
      "DYNAMIC_EXECUTION=0, or allow unsafe-eval only on the /editor/booba.js?worker=1 response. " +
      "The editor document does not need unsafe-eval.");
  }
  return new Error(message);
}

async function loadOcctFactory() {
  if (typeof globalThis.occtimportjs === "function") return globalThis.occtimportjs;
  // Capture the vendor's UMD factory through its AMD branch without evaluating
  // fetched text or creating a blob script. This runs only in our isolated worker.
  let factory;
  const previous = globalThis.define;
  const define = (_dependencies, createFactory) => { factory = createFactory(); };
  define.amd = {};
  globalThis.define = define;
  try {
    await import("/editor/vendor/occt/occt-import-js.js");
  } finally {
    if (previous === undefined) delete globalThis.define;
    else globalThis.define = previous;
  }
  if (typeof factory !== "function") throw new Error("The local OCCT UMD factory is unavailable");
  globalThis.occtimportjs = factory;
  return factory;
}

async function getOcct() {
  if (!occtPromise) {
    occtPromise = loadOcctFactory().then((factory) => factory({
      locateFile: (name) => `/editor/vendor/occt/${name}`,
    })).catch((error) => {
      occtPromise = undefined;
      throw importError(error);
    });
  }
  return occtPromise;
}

function readStep(occt, input) {
  const imported = occt.ReadStepFile(input, {
    linearUnit: "millimeter",
    linearDeflectionType: "bounding_box_ratio",
    linearDeflection: 0.001,
    angularDeflection: 0.3,
  });
  if (!imported.success || !imported.meshes?.length) {
    throw new Error("OCCT could not import any STEP meshes");
  }
  return imported;
}

async function importStepInWorker(input) {
  if (typeof Worker !== "function") throw new Error("STEP import requires Web Worker support");
  const url = new URL(import.meta.url);
  url.search = "?worker=1";
  const worker = new Worker(url, {type: "module", name: "booba-step-import"});
  try {
    return await new Promise((resolve, reject) => {
      const timeout = setTimeout(() => {
        reject(new Error("STEP import timed out after 60 seconds; the import worker was stopped"));
      }, IMPORT_TIMEOUT_MS);
      const finish = (callback, value) => {
        clearTimeout(timeout);
        callback(value);
      };
      worker.onmessage = ({data}) => {
        if (data?.ok) finish(resolve, data.imported);
        else finish(reject, new Error(data?.error || "STEP import worker failed"));
      };
      worker.onerror = (event) => {
        event.preventDefault();
        finish(reject, importError(event.error || event.message || "STEP worker failed to load; check its CSP"));
      };
      worker.onmessageerror = () => finish(reject, new Error("STEP worker returned unreadable geometry"));
      // Do not detach the caller's buffer; orientation changes may reuse it.
      const buffer = input.slice().buffer;
      worker.postMessage({buffer}, [buffer]);
    });
  } finally {
    worker.terminate();
  }
}

if (typeof WorkerGlobalScope !== "undefined" && globalThis instanceof WorkerGlobalScope) {
  globalThis.onmessage = async ({data}) => {
    try {
      const occt = await getOcct();
      const imported = readStep(occt, new Uint8Array(data.buffer));
      globalThis.postMessage({ok: true, imported});
    } catch (error) {
      globalThis.postMessage({ok: false, error: importError(error).message});
    }
  };
}

function validateOrientation(orientation) {
  if (!Array.isArray(orientation) || orientation.length !== 3 ||
      !orientation.every((value) => typeof value === "number" && Number.isFinite(value))) {
    throw new Error("Orientation must be three finite XYZ radians");
  }
}

function makeGeometry(mesh) {
  const positions = mesh.attributes?.position?.array;
  const indices = mesh.index?.array;
  if (!positions || positions.length < 9 || positions.length % 3 ||
      !positions.every(Number.isFinite) || !indices || indices.length < 3 || indices.length % 3 ||
      !indices.every((i) => Number.isInteger(i) && i >= 0 && i < positions.length / 3)) {
    throw new Error("OCCT returned invalid or empty triangle geometry");
  }
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute("position", new THREE.Float32BufferAttribute(positions, 3));
  geometry.setIndex(indices);
  geometry.computeVertexNormals();
  geometry.computeBoundingBox();
  return geometry;
}

function viewCamera(box, direction, up) {
  const center = box.getCenter(new THREE.Vector3());
  const size = box.getSize(new THREE.Vector3());
  const radius = size.length() / 2;
  const axis = direction.clone().normalize();
  const right = new THREE.Vector3().crossVectors(up, axis).normalize();
  const vertical = new THREE.Vector3().crossVectors(axis, right).normalize();
  let halfWidth = 0;
  let halfHeight = 0;
  // Fit the projected bounding-box corners, including long diagonal parts.
  for (const x of [box.min.x, box.max.x]) {
    for (const y of [box.min.y, box.max.y]) {
      for (const z of [box.min.z, box.max.z]) {
        const corner = new THREE.Vector3(x, y, z).sub(center);
        halfWidth = Math.max(halfWidth, Math.abs(corner.dot(right)));
        halfHeight = Math.max(halfHeight, Math.abs(corner.dot(vertical)));
      }
    }
  }
  const aspect = WIDTH / HEIGHT;
  const half = Math.max(halfHeight, halfWidth / aspect, radius * 0.05) * 1.3;
  const camera = new THREE.OrthographicCamera(-half * aspect, half * aspect, half, -half,
    radius * 0.001, radius * 10);
  camera.position.copy(center).addScaledVector(axis, radius * 4);
  camera.up.copy(vertical);
  camera.lookAt(center);
  camera.updateProjectionMatrix();
  return camera;
}

export async function renderStepPreview(bytes, orientation = [0, 0, 0]) {
  validateOrientation(orientation);
  const input = bytes instanceof ArrayBuffer ? new Uint8Array(bytes) :
    ArrayBuffer.isView(bytes) ? new Uint8Array(bytes.buffer, bytes.byteOffset, bytes.byteLength) : null;
  if (!input?.byteLength) throw new Error("STEP bytes are required");
  const imported = await importStepInWorker(input);
  const geometries = [];
  let material;
  let renderer;
  try {
    const scene = new THREE.Scene();
    const group = new THREE.Group();
    material = new THREE.MeshStandardMaterial({
      color: 0x345d82, roughness: 0.65, metalness: 0.05, side: THREE.DoubleSide,
    });
    for (const mesh of imported.meshes) {
      const geometry = makeGeometry(mesh);
      geometries.push(geometry);
      group.add(new THREE.Mesh(geometry, material));
    }
    group.rotation.set(...orientation, "XYZ");
    group.updateMatrixWorld(true);
    const originalBox = new THREE.Box3().setFromObject(group);
    const center = originalBox.getCenter(new THREE.Vector3());
    // Keep large absolute CAD coordinates away from the camera origin.
    group.position.sub(center);
    group.updateMatrixWorld(true);
    const box = new THREE.Box3().setFromObject(group);
    const size = box.getSize(new THREE.Vector3());
    if (!Number.isFinite(size.length()) || size.length() <= 0) {
      throw new Error("STEP model has empty bounds");
    }
    scene.add(group);
    scene.add(new THREE.HemisphereLight(0xffffff, 0x8795a3, 2));
    const light = new THREE.DirectionalLight(0xffffff, 2.5);
    light.position.set(3, 4, 5);
    scene.add(light);
    renderer = new THREE.WebGLRenderer({antialias: true, preserveDrawingBuffer: true});
    renderer.setPixelRatio(1);
    renderer.setSize(WIDTH, HEIGHT, false);
    renderer.setClearColor(0xf7f9fc, 1);
    renderer.setScissorTest(true);
    const views = [
      ["Top", 0, 384, new THREE.Vector3(0, 1, 0), new THREE.Vector3(0, 0, -1)],
      ["Side", 512, 384, new THREE.Vector3(1, 0, 0), new THREE.Vector3(0, 1, 0)],
      ["Dimetry", 0, 0, new THREE.Vector3(1, 0.5, 1), new THREE.Vector3(0, 1, 0)],
      ["Isometry", 512, 0, new THREE.Vector3(1, 1, 1), new THREE.Vector3(0, 1, 0)],
    ];
    for (const [, x, y, direction, up] of views) {
      await new Promise((resolve) => setTimeout(resolve, 0));
      renderer.setViewport(x, y, WIDTH / 2, HEIGHT / 2);
      renderer.setScissor(x, y, WIDTH / 2, HEIGHT / 2);
      renderer.render(scene, viewCamera(box, direction, up));
      // Validate pixels before adding labels, which could hide an empty render.
      const gl = renderer.getContext();
      const pixels = new Uint8Array(512 * 384 * 4);
      gl.readPixels(x, y, 512, 384, gl.RGBA, gl.UNSIGNED_BYTE, pixels);
      let visible = 0;
      for (let i = 0; i < pixels.length; i += 4) {
        if (Math.max(pixels[i], pixels[i + 1], pixels[i + 2]) < 220 && pixels[i + 3] > 128) visible++;
      }
      if (visible < 64) throw new Error("STEP preview contains a blank view");
    }
    const canvas = document.createElement("canvas");
    canvas.width = WIDTH;
    canvas.height = HEIGHT;
    const context = canvas.getContext("2d");
    if (!context) throw new Error("Canvas is unavailable");
    context.drawImage(renderer.domElement, 0, 0);
    context.font = "600 20px Arial, sans-serif";
    context.textBaseline = "top";
    for (const [label, x, y] of views) {
      context.fillStyle = "#f7f9fc";
      context.fillRect(x + 10, HEIGHT - y - 384 + 10, 120, 32);
      context.fillStyle = "#233c52";
      context.fillText(label, x + 18, HEIGHT - y - 384 + 16);
    }
    const blob = await new Promise((resolve, reject) => canvas.toBlob(
      (value) => value?.size ? resolve(value) : reject(new Error("PNG encoding failed")), "image/png"));
    return {
      blob, dataUrl: canvas.toDataURL("image/png"),
      dimensions: {width: WIDTH, height: HEIGHT, x: size.x, y: size.y, z: size.z},
      meshes: geometries.length,
    };
  } finally {
    for (const geometry of geometries) geometry.dispose();
    material?.dispose();
    renderer?.dispose();
    renderer?.forceContextLoss();
  }
}
