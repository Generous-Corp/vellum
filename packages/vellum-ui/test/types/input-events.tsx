import { View } from '@vellum/ui';

// Keep the public declaration aligned with the event names materialized by the
// runtime. A consumer should be able to author each independent handler.
const inputEvents = (
    <View
        id="input-events"
        onKeyDown={(event) => { const key: string = event.key; void key; }}
        onKeyUp={(event) => { const key: string = event.key; void key; }}
        onDrag={(event) => { const delta: number = event.deltaX + event.deltaY; void delta; }}
        onRelease={(event) => { const x: number = event.x; void x; }}
        onCancel={(event) => { const cancelled: boolean = event.over; void cancelled; }}
    />
);

void inputEvents;
