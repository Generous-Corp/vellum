import { View } from '@vellum/ui';

// Keep the public declaration aligned with the event names materialized by the
// runtime. A consumer should be able to author each independent handler.
const inputEvents = (
    <View
        id="input-events"
        onKeyDown={() => {}}
        onKeyUp={() => {}}
        onDrag={() => {}}
        onRelease={() => {}}
        onCancel={() => {}}
    />
);

void inputEvents;
