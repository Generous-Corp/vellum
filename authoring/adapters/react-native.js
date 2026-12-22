const allowedImports = new Set([
  'View', 'Text', 'Pressable', 'TouchableOpacity', 'TouchableHighlight',
  'ScrollView', 'TextInput', 'StyleSheet',
]);

const supportedTags = new Set([
  'View', 'Text', 'Pressable', 'TouchableOpacity', 'TouchableHighlight',
  'ScrollView', 'TextInput', 'Fragment',
]);

function sourceText(input) {
  return typeof input === 'string' ? input : input?.input ?? '';
}

function importsAreSupported(source) {
  if (/\bimport\s*["']/.test(source)) return false;
  const imports = [...source.matchAll(/\bimport\s+([\s\S]*?)\bfrom\s+["']([^"']+)["']/g)];
  let hasReactNative = false;
  for (const match of imports) {
    const module = match[2];
    if (module === 'react') continue;
    if (module !== 'react-native') return false;
    hasReactNative = true;
    const names = match[1].match(/\{([^}]*)\}/)?.[1]
      ?.split(',').map(name => name.trim().replace(/\s+as\s+.+$/, '')) ?? [];
    if (names.length === 0 || names.some(name => !allowedImports.has(name))) return false;
  }
  return hasReactNative;
}

export function adaptReactNative(input) {
  const source = sourceText(input);
  const lower = source.toLowerCase();
  if (!/export\s+default/.test(source) || !/\bfrom\s+["']react["']/.test(source) || !importsAreSupported(source)) {
    return {ok: false, code: 'invalid-react-native'};
  }
  if (!lower.includes('stylesheet.create(')) {
    return {ok: false, code: 'missing-react-native-styles'};
  }
  const rejected = [
    'react-native-reanimated', 'reanimated', '@react-navigation', 'react-navigation',
    'expo-', 'nativewind', 'classname', 'animated.', 'linking', 'asyncstorage',
    'dimensions', 'platform.', 'modal', 'flatlist', 'sectionlist', 'virtualizedlist',
    'keyboardavoidingview', 'safeareaview', 'panresponder', 'gesture-handler',
    'nativemodules', 'requirecomponent', 'requirenativecomponent', 'style={[', '<canvas',
  ];
  if (rejected.some(marker => lower.includes(marker)) || /\bstyle\s*=\s*\{\s*\[/.test(source)) {
    return {ok: false, code: 'unsupported-react-native-surface'};
  }
  const elements = [...source.matchAll(/<\/?([A-Za-z][\w]*)\b/g)].map(match => match[1]);
  if (elements.some(element => !supportedTags.has(element))) {
    return {ok: false, code: 'unsupported-react-native-element'};
  }
  return {
    ok: true,
    source: 'react-native',
    formatVersion: '1',
    parserVersion: '0.1',
    payload: {tsx: source, elements: [...new Set(elements)], styleSheet: true, unit: 'css-pixels'},
  };
}

export default adaptReactNative;
