/** Sidebar toggle and global context-menu close, moved out of inline HTML. */
function toggleSidebar(forceOpen) {
    const sidebar = document.querySelector('.sidebar');
    const overlay = document.querySelector('.sidebar-overlay');
    const burger = document.querySelector('.hamburger');
    if (!sidebar) return;
    const nextOpen = typeof forceOpen === 'boolean' ? forceOpen : !sidebar.classList.contains('open');
    sidebar.classList.toggle('open', nextOpen);
    overlay?.classList.toggle('active', nextOpen);
    if (burger) burger.setAttribute('aria-expanded', nextOpen ? 'true' : 'false');
}
window.toggleSidebar = toggleSidebar;

document.addEventListener('click', () => {
    const cm = document.getElementById('contextMenu');
    if (cm) cm.style.display = 'none';
});
