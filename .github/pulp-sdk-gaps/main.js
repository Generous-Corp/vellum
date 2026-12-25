const root = createCol("root");
setFlex("root", "padding", 24);
setFlex("root", "gap", 16);
setFlex("root", "align_items", "center");
setBackground("root", "#1a1a2e");

const title = createLabel("title", "MyGain", "root");
setFontSize("title", 18);
setFontWeight("title", 700);
setTextColor("title", "#e0e0e0");

// A knob bound to the Gain parameter.
const knob = createKnob("gain-knob", "root");
setFlex("gain-knob", "width", 80);
setFlex("gain-knob", "height", 80);
setValue("gain-knob", getParam("Gain"));
setLabel("gain-knob", "Gain");
on("gain-knob", "change", (v) => {
    setParam("Gain", v);
});

// A readout that maps the knob's 0..1 position to -60..+24 dB.
const readout = createLabel("readout", "0.0 dB", "root");
setFontSize("readout", 14);
setTextColor("readout", "#888888");
on("gain-knob", "change", (v) => {
    const db = -60 + v * 84;
    setText("readout", db.toFixed(1) + " dB");
});
{
