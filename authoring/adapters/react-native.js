const elements = /\b(?:View|Text|Pressable|Touchable\w*|ScrollView|TextInput)\b/g;
const forbidden = /from\s+["'](?:expo|react-navigation)["']|\b(?:Image|WebView|NativeModules|Platform\.OS|Animated)\b/;
function sourceText(input) { return typeof input === 'string' ? input : input?.input ?? ''; }
export function adaptReactNative(input) {
  const source = sourceText(input);
  if (!/from\s+["']react-native["']/.test(source)) return {ok: false, code: 'invalid-react-native'};
  if (forbidden.test(source)) return {ok: false, code: 'unsupported-react-native-surface'};
  const roots = [...source.matchAll(/<([A-Z][\w]*)\b/g)].map(match => match[1]);
  if (!roots.some(name => elements.test(name))) return {ok: false, code: 'missing-react-native-root'};
  const styleSheet = /StyleSheet\.create\s*\(/.test(source);
  return {ok: true, source: 'react-native', formatVersion: '1', parserVersion: '0.1', payload: {tsx: source, elements: [...new Set(roots)], styleSheet, unit: 'css-pixels'}};
}
export default adaptReactNative;
