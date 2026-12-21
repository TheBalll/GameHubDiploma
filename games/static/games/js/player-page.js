document.querySelectorAll(".player img").forEach(image => {
    if (image.complete && !image.naturalWidth) image.remove();
    else image.addEventListener("error", () => image.remove(), {once: true});
});
