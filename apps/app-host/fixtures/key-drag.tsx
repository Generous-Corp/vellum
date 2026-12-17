import { Stack, Text, View, mount, useState } from '@vellum/ui';

function KeyDragProof() {
    const [status, setStatus] = useState('ready');
    return (
        <Stack id="instrument" style={{width: 180, height: 100}}
            onKeyDown={(event) => setStatus(`held ${event.key}`)}
            onKeyUp={(event) => setStatus(`released ${event.key}`)}>
            <View id="knob" style={{width: 60, height: 40, backgroundColor: '#4830a0'}}
                onDrag={(event) => setStatus(`dragged ${event.deltaX},${event.deltaY}`)} />
            <Text id="status">{status}</Text>
        </Stack>
    );
}

mount(KeyDragProof);
