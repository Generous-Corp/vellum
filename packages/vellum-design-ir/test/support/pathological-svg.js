// Hostile SVG asset text, sized by N, shared by the work-count and CPU-time
// tests. This module must not import the importer: the work-count test has to
// load it only after coverage has started.
export function pathologicalInputs(N) {
    return {
        'spaces': ' '.repeat(N),
        'an unterminated url(': `url(${' '.repeat(N)}!`,
        'an unterminated local url(': `url(#a${' '.repeat(N)}x`,
        'nested parentheses': '('.repeat(N),
        'unbalanced parentheses': `${'(('.repeat(N / 2)})`,
        'closing parentheses': ')'.repeat(N),
        'an unterminated colour function': `rgb(${' '.repeat(N)}!`,
        'a long digit run': `${'1'.repeat(N)}x`,
        'a long fraction before a percent': `1.${'1'.repeat(N)}%x`,
        'a long exponent': `1e${'1'.repeat(N)}`,
        'repeated comment openers': '<!--'.repeat(N / 4),
        'repeated CSS comment openers': '/*'.repeat(N / 2),
        'a long scheme without a colon': `${'a'.repeat(N)}!`,
        'an unterminated tag of attributes': `<a${' b="c"'.repeat(N / 6)}`,
        'an unterminated tag of spaces': `<a${' '.repeat(N)}`,
        'a near-miss important': `x${' '.repeat(N)}!importan`,
        'repeated ampersands': '&amp'.repeat(N / 4),
        'repeated url openers': 'url('.repeat(N / 4),
        'repeated transforms': 'matrix('.repeat(N / 7),
    };
}

const wrap = (body) => `<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10">${body}</svg>`;

export function pathologicalSvgs(N) {
    const inputs = Object.entries(pathologicalInputs(N));
    const svgs = { 'the reported unterminated url(': `<svg xmlns="http://www.w3.org/2000/svg"><rect fill="url(${' '.repeat(N)}!"/></svg>` };
    for (const [shape, input] of inputs) {
        if (/[<&"]/.test(input)) continue;
        for (const attribute of ['fill', 'style', 'transform', 'd', 'points', 'stop-color', 'clip-path', 'id']) {
            svgs[`${shape} in ${attribute}`] = wrap(`<path ${attribute}="${input}"/>`);
        }
    }
    for (const [shape, input] of inputs) {
        const body = input.replace(/[<&]/g, ' ');
        svgs[`${shape} as title text`] = wrap(`<title>${body}</title><rect width="1" height="1"/>`);
        svgs[`${shape} as text`] = wrap(`<text>${body}</text>`);
    }
    return svgs;
}
