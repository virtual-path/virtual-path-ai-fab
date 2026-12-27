// STL loading wrapper: fetch + parse via three's STLLoader, with validation,
// timeout handling and a CAD-space bounding box (mm).
import { Box3, Vector3, type BufferGeometry } from 'three';
import { STLLoader } from 'three/examples/jsm/loaders/STLLoader.js';

export interface StlLoadResult {
  geometry: BufferGeometry;
  /** Extents in the STL's native axes (mm): x, y, z. */
  bbox: { x: number; y: number; z: number };
  triangles: number;
}

/**
 * Load an STL file and return its geometry plus bounding-box extents.
 * Rejects with a human-readable (Chinese) error message on failure.
 */
export function loadStlGeometry(url: string, timeoutMs = 45000): Promise<StlLoadResult> {
  return new Promise<StlLoadResult>((resolve, reject) => {
    const loader = new STLLoader();
    let settled = false;

    const finish = (fn: () => void) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      fn();
    };

    const timer = setTimeout(() => {
      finish(() => reject(new Error('加载 STL 模型超时，请检查后端文件服务是否可用')));
    }, timeoutMs);

    loader.load(
      url,
      (geometry) => {
        if (settled) {
          geometry.dispose();
          return;
        }
        try {
          const position = geometry.getAttribute('position');
          if (!position || position.count === 0) {
            geometry.dispose();
            finish(() => reject(new Error('STL 文件为空或不包含三角网格')));
            return;
          }
          geometry.computeBoundingBox();
          const box = geometry.boundingBox ?? new Box3();
          const size = new Vector3();
          box.getSize(size);
          if (!(size.x > 0) && !(size.y > 0) && !(size.z > 0)) {
            geometry.dispose();
            finish(() => reject(new Error('STL 模型尺寸无效（包围盒为 0）')));
            return;
          }
          finish(() =>
            resolve({
              geometry,
              bbox: { x: size.x, y: size.y, z: size.z },
              triangles: Math.floor(position.count / 3),
            }),
          );
        } catch (err) {
          geometry.dispose();
          finish(() => reject(err instanceof Error ? err : new Error(String(err))));
        }
      },
      undefined,
      (err: unknown) => {
        const detail =
          err instanceof Error
            ? err.message
            : typeof err === 'string'
              ? err
              : err && typeof err === 'object' && 'message' in err
                ? String((err as { message: unknown }).message)
                : '';
        finish(() =>
          reject(new Error(detail ? `无法加载 STL 模型（${detail}）` : '无法加载 STL 模型，文件可能不存在或后端未启动')),
        );
      },
    );
  });
}
