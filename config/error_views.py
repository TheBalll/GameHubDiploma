from django.http import HttpResponse, JsonResponse
from django.template.loader import get_template
from django.utils.cache import patch_vary_headers


ERROR_COPY = {
    403: ("Access denied", "You don't have permission to access this page."),
    404: ("Page not found", "The page you're looking for doesn't exist or has been moved."),
    500: ("Something went wrong", "An unexpected error occurred. Please try again later."),
}


def _error_response(request, status):
    title, description = ERROR_COPY[status]
    prefers_json = request.get_preferred_type(("text/html", "application/json")) == "application/json"
    if prefers_json or request.headers.get("X-Requested-With") == "XMLHttpRequest":
        response = JsonResponse({"error": description}, status=status)
    else:
        # Render without request context so a database failure cannot break the error page.
        html = get_template("games/error_page.html").render({
            "status": status,
            "title": title,
            "description": description,
        })
        response = HttpResponse(html, status=status)
    response["Cache-Control"] = "no-store"
    patch_vary_headers(response, ("Accept", "X-Requested-With"))
    return response


def forbidden(request, exception):
    return _error_response(request, 403)


def not_found(request, exception):
    return _error_response(request, 404)


def server_error(request):
    return _error_response(request, 500)


def csrf_failure(request, reason=""):
    return _error_response(request, 403)
