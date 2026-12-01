from rest_framework.permissions import BasePermission


def _ok(u):
    """Signed in, and not stuck on the forced password change."""
    return bool(u and u.is_authenticated and not u.must_change_password)


class IsSettled(BasePermission):
    """Default for every endpoint: a user who must change the password can do nothing else until they have.

    Marketing users are refused here unless the view says allow_marketing = True. That keeps every Collections endpoint closed to
    them without each one having to remember to check, and a Collections endpoint added later is closed to them too."""

    def has_permission(self, request, view):
        if not _ok(request.user):
            return False
        if request.user.is_marketing and not getattr(view, "allow_marketing", False):
            return False
        return True


class IsHead(BasePermission):
    def has_permission(self, request, view):
        return _ok(request.user) and request.user.is_head


class IsAdmin(BasePermission):
    def has_permission(self, request, view):
        return _ok(request.user) and request.user.is_admin


class IsMarketing(BasePermission):
    """Marketing Head or Marketing Agent."""

    def has_permission(self, request, view):
        return _ok(request.user) and request.user.is_marketing


class IsMktHead(BasePermission):
    """Marketing Head. The Admin may open these too (to support the team), as the Admin may open the Head's screens."""

    def has_permission(self, request, view):
        return _ok(request.user) and (request.user.is_mkt_head or request.user.is_admin)
