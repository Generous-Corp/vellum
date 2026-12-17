import { Stack, Text, TextInput, TextRun, View, type Style, type TextRunStyle } from '@vellum/ui';

declare const active: boolean;
declare const panel: Style;
declare const runStyle: TextRunStyle;

// Optional props accept an explicit `undefined` under exactOptionalPropertyTypes.
export const conditional = (
    <Stack
        id={active ? 'on' : undefined}
        style={active ? panel : undefined}
        accessibilityLabel={active ? 'Active' : undefined}
        accessibilityState={active ? { selected: true } : undefined}
        scroll={active ? 'vertical' : undefined}
        onPress={active ? 'press' : undefined}
    >
        <Text text={active ? 'Active' : undefined} />
        <View key={active ? 1 : undefined} />
        <TextRun text={active ? 'run' : undefined} style={active ? runStyle : undefined} />
        <TextInput
            id="field"
            value=""
            onChange="change"
            placeholder={active ? 'Name' : undefined}
            selection={active ? { start: 0, end: 0 } : undefined}
        />
    </Stack>
);

// A text run has no drop shadow, so the style type rejects one.
export const shadowedRun = (
    // @ts-expect-error TextRun does not support dropShadow
    <TextRun text="run" style={{ dropShadow: { color: '#000000' } }} />
);
