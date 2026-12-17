const catalogBack = document.querySelector("[data-catalog-back]");
if (catalogBack && document.referrer && history.length > 1) {
    const source = new URL(document.referrer);
    const catalog = new URL(catalogBack.href);
    const search = new URL(catalogBack.dataset.catalogBack, location.origin);
    if (source.origin === location.origin && [catalog.pathname, search.pathname].includes(source.pathname)) {
        catalogBack.href = source.href;
        catalogBack.textContent = "Back to results";
        catalogBack.addEventListener("click", event => {
            if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
            const current = window.navigation?.currentEntry;
            const previous = current && window.navigation.entries().findLast(entry =>
                entry.index < current.index && entry.url === source.href);
            if (previous) {
                event.preventDefault();
                history.go(previous.index - current.index);
            } else if (!location.hash) {
                event.preventDefault();
                history.back();
            }
        });
    }
}
