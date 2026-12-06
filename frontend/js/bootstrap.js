// Initialize
const app = new BoreliaApp();

document.getElementById('segyCanvas')?.addEventListener('click', (event) => app._onSegyClick(event));

// Expose the singleton so standalone modules can read the current role/token.
window.app = app;
