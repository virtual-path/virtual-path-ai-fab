// Geometry post-processing for STL part previews.
//
// STLLoader hands back a non-indexed triangle soup whose normals are flat face
// normals, so curved CAD geometry (bores, fillets, cylinders) shades faceted.
// `smoothCreaseNormals` recomputes vertex normals with a crease angle: faces
// meeting along an edge within `creaseDeg` share a smooth (area-weighted)
// normal, while sharper machined edges stay hard. No vertex welding is
// required, so UV/attribute layout stays untouched.
import { BufferAttribute, type BufferGeometry } from 'three';

/** Upper bound on triangle count for smoothing (keeps the main thread responsive). */
const MAX_SMOOTH_TRIS = 320_000;

export function smoothCreaseNormals(geometry: BufferGeometry, creaseDeg = 36): boolean {
  const pos = geometry.getAttribute('position');
  if (!pos || pos.count < 3 || pos.count % 3 !== 0) return false;
  const triCount = pos.count / 3;
  if (triCount > MAX_SMOOTH_TRIS) return false;

  const faceNx = new Float32Array(triCount);
  const faceNy = new Float32Array(triCount);
  const faceNz = new Float32Array(triCount);
  const faceArea = new Float32Array(triCount);

  for (let t = 0; t < triCount; t++) {
    const i = t * 3;
    const ax = pos.getX(i);
    const ay = pos.getY(i);
    const az = pos.getZ(i);
    const ux = pos.getX(i + 1) - ax;
    const uy = pos.getY(i + 1) - ay;
    const uz = pos.getZ(i + 1) - az;
    const vx = pos.getX(i + 2) - ax;
    const vy = pos.getY(i + 2) - ay;
    const vz = pos.getZ(i + 2) - az;
    const nx = uy * vz - uz * vy;
    const ny = uz * vx - ux * vz;
    const nz = ux * vy - uy * vx;
    const len = Math.hypot(nx, ny, nz);
    if (len > 1e-12) {
      faceNx[t] = nx / len;
      faceNy[t] = ny / len;
      faceNz[t] = nz / len;
      faceArea[t] = len * 0.5;
    }
  }

  // Bucket triangle corners that occupy the same position (quantized to 1e-4).
  const groups = new Map<string, number[]>();
  for (let v = 0; v < pos.count; v++) {
    const key = `${Math.round(pos.getX(v) * 1e4)},${Math.round(pos.getY(v) * 1e4)},${Math.round(pos.getZ(v) * 1e4)}`;
    const bucket = groups.get(key);
    if (bucket) bucket.push(v);
    else groups.set(key, [v]);
  }

  const deg = Math.max(1, Math.min(89, creaseDeg));
  const cosT = Math.cos((deg * Math.PI) / 180);
  const normals = new Float32Array(pos.count * 3);

  for (const group of groups.values()) {
    const k = group.length;
    if (k === 1) {
      const v = group[0];
      const ft = (v / 3) | 0;
      normals[v * 3] = faceNx[ft];
      normals[v * 3 + 1] = faceNy[ft];
      normals[v * 3 + 2] = faceNz[ft];
      continue;
    }
    for (let a = 0; a < k; a++) {
      const v = group[a];
      const ft = (v / 3) | 0;
      const fnx = faceNx[ft];
      const fny = faceNy[ft];
      const fnz = faceNz[ft];
      let sx = 0;
      let sy = 0;
      let sz = 0;
      for (let b = 0; b < k; b++) {
        const fu = (group[b] / 3) | 0;
        const ux = faceNx[fu];
        const uy = faceNy[fu];
        const uz = faceNz[fu];
        const dot = fnx * ux + fny * uy + fnz * uz;
        if (dot >= cosT) {
          // Area weighting keeps large planar faces from tilting at fillets.
          const w = faceArea[fu] > 0 ? faceArea[fu] : 1;
          sx += ux * w;
          sy += uy * w;
          sz += uz * w;
        }
      }
      const len = Math.hypot(sx, sy, sz);
      if (len > 1e-12) {
        normals[v * 3] = sx / len;
        normals[v * 3 + 1] = sy / len;
        normals[v * 3 + 2] = sz / len;
      } else {
        normals[v * 3] = fnx;
        normals[v * 3 + 1] = fny;
        normals[v * 3 + 2] = fnz;
      }
    }
  }

  geometry.setAttribute('normal', new BufferAttribute(normals, 3));
  return true;
}
