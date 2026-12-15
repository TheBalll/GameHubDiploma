document.querySelectorAll(".gh-hero img").forEach(image => {
    const removeUnavailableImage = () => image.remove();
    image.addEventListener("error", removeUnavailableImage, { once: true });
    if (image.complete && !image.naturalWidth) removeUnavailableImage();
});
