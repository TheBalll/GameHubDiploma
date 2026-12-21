document.querySelectorAll(".gh-hero img, .gh-detail-hero img, .catalog-highlights img").forEach(image => {
    const removeUnavailableImage = () => image.remove();
    image.addEventListener("error", removeUnavailableImage, { once: true });
    if (image.complete && !image.naturalWidth) removeUnavailableImage();
});
