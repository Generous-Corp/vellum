import { detectSource } from './source-detect.js';
import { adaptClaudeDesign } from './adapters/claude-design.js';
import { adaptDesignMd } from './adapters/design-md.js';
import { adaptPencil } from './adapters/pencil.js';
import { adaptReactNative } from './adapters/react-native.js';
import { adaptStitch } from './adapters/stitch.js';
import { adaptV0 } from './adapters/v0.js';

const adapters = Object.freeze({ claude: adaptClaudeDesign, designmd: adaptDesignMd, pencil: adaptPencil, 'react-native': adaptReactNative, stitch: adaptStitch, v0: adaptV0 });

export function routeSource(input, options = {}) {
  const detection = options.source ? {source: options.source, formatVersion: options.formatVersion ?? ''} : detectSource(input, options);
  if (!detection.source) return { ok: false, code: 'unknown-source', detection };
  const adapter = adapters[detection.source];
  if (!adapter) return { ok: false, code: 'unsupported-source', detection };
  const result = adapter(input, {...options, detection});
  return {...result, detection};
}

export function adapterFor(source) { return adapters[source] ?? null; }
export const supportedSources = Object.freeze(Object.keys(adapters));
