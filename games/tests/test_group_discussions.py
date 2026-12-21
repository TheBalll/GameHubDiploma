from django.contrib.auth.models import User
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from games.models import (
    UserProfile, Game, Community, CommunityMembership, CommunityPost, CommunityComment, CommunityPostLike, CommunityReport,
)


@override_settings(DEBUG=True, GAMEHUB_PRESENTATION=False)
class DiscussionTests(TestCase):
    def setUp(self):
        self.client = Client(HTTP_HOST="localhost")
        self.user = User.objects.create_user(username="reader")
        self.writer = User.objects.create_user(username="writer")
        self.staff = User.objects.create_superuser(username="reviewer")
        self.client.force_login(self.user)
        self.game = Game.objects.create(title="Test", release_year=2025)
        self.group = Community.objects.create(game=self.game, name="Test", slug="test")
        for user in (self.user, self.writer):
            CommunityMembership.objects.create(community=self.group, user=user)
        self.post = self.create_post("First")
        self.path = reverse("game_group", args=[self.game.pk])
        self.thread = self.path + "?topic=" + str(self.post.pk)

    def create_post(self, title):
        return CommunityPost.objects.create(community=self.group, game=self.game, author=self.writer,
            title=title, content="Ideas", category="general", moderation_status="approved")

    def send(self, action, **data):
        return self.client.post(self.path, {"post_id":self.post.pk, "action":action, **data})

    def test_author_names_and_compact_byline(self):
        self.send("comment", content="Welcome")
        for path in (self.path, self.thread):
            response = self.client.get(path)
            self.assertContains(response, '<bdi class="gh-author">@writer</bdi>')
            self.assertNotContains(response, 'Community member ·')
        self.assertContains(response, '<bdi class="gh-author">@reader</bdi>')
        self.writer.username = "private@example.org"
        self.writer.save()
        self.assertNotContains(self.client.get(self.thread), "private@example.org")

    def test_author_links_for_posts_and_replies(self):
        UserProfile.objects.update_or_create(user=self.writer, defaults={"avatar": "profile_avatars/writer.jpg"})
        self.send("comment", content="Hello")
        response = self.client.get(self.thread)
        self.assertContains(response, 'src="/media/profile_avatars/writer.jpg"', count=1)
        for author in (self.writer, self.user):
            url = reverse("public_profile", args=[author.pk])
            self.assertContains(response, f'class="gh-byline" href="{url}"')
        self.writer.is_active = False
        self.writer.save()
        response = self.client.get(self.path)
        self.assertNotContains(response, "writer.jpg")
        self.assertNotContains(response, 'class="gh-byline"')

    def test_like_repeat_and_sort(self):
        newer = self.create_post("Second")
        for _ in range(2):
            self.assertEqual(self.send("like").status_code, 302)
        self.assertEqual(CommunityPostLike.objects.count(), 1)
        self.assertEqual(self.client.get(self.path).context["entries"][0], newer)
        self.assertEqual(self.client.get(self.path, {"sort":"popular"}).context["entries"][0], self.post)
        self.send("unlike")
        self.assertFalse(CommunityPostLike.objects.exists())

    def test_comment_visibility_and_review(self):
        self.create_post("Second")
        self.send("comment", content="My strategy")
        comment = CommunityComment.objects.get()
        self.assertContains(self.client.get(self.thread), "My strategy")
        self.client.force_login(self.writer)
        self.assertContains(self.client.get(self.thread), "My strategy")
        self.assertEqual(comment.moderation_status, "approved")
        comment.moderation_status = "pending"
        comment.save()
        self.assertNotContains(self.client.get(self.thread), "My strategy")
        self.assertContains(self.client.get(self.path), "data-replies>0")
        self.client.force_login(self.staff)
        self.assertContains(self.client.get(self.thread), "Approve")
        self.assertEqual(self.send("approve", comment_id=comment.pk, revision=comment.updated_at.isoformat()).status_code, 302)
        self.client.force_login(self.writer)
        self.assertContains(self.client.get(self.thread), "My strategy")
        self.assertEqual(self.client.get(self.path, {"sort":"discussed"}).context["entries"][0], self.post)

    def test_ownership_revision_and_delete(self):
        rev = self.post.updated_at.isoformat()
        self.assertEqual(self.send("remove", revision=rev).status_code, 403)
        self.client.force_login(self.writer)
        self.send("edit", title="Edited", category="tips", content="Better", revision=rev)
        self.post.refresh_from_db()
        self.assertEqual(self.post.moderation_status, "approved")
        self.assertEqual(self.send("remove", revision=rev).status_code, 409)
        self.send("remove", revision=self.post.updated_at.isoformat())
        self.assertNotContains(self.client.get(self.path), "Edited")

    def test_report_and_review(self):
        for _ in range(2):
            self.send("report", category="spam")
        self.assertEqual(CommunityReport.objects.count(), 1)
        self.assertContains(self.client.get(self.path), "Reported")
        self.client.force_login(self.staff)
        self.assertContains(self.client.get(self.path), "Hide content")
        self.send("uphold", revision=self.post.updated_at.isoformat())
        self.assertEqual(CommunityReport.objects.get().status, "upheld")
        self.assertEqual(self.client.get(self.thread).status_code, 404)

    def test_scope_and_permissions(self):
        self.send("comment", content="Test comment")
        other = self.create_post("Other")
        self.assertEqual(self.send("remove", post_id=other.pk, comment_id=CommunityComment.objects.get().pk).status_code, 404)
        self.assertEqual(self.send("comment", content="https://example.com").status_code, 400)
        game = Game.objects.create(title="Second", release_year=2026)
        self.assertEqual(self.client.get(reverse("game_group", args=[game.pk]), {"topic":other.pk}).status_code, 404)
        self.client.force_login(self.staff)
        self.assertEqual(self.send("like").status_code, 403)

    def test_async_and_csrf(self):
        data = {"action":"like", "post_id": self.post.pk}
        self.assertEqual(self.client.post(self.path, data, HTTP_X_DISCUSSION_OWNER="wrong").status_code, 403)
        strict = Client(HTTP_HOST="localhost", enforce_csrf_checks=True)
        strict.force_login(self.user)
        self.assertEqual(strict.post(self.path, data).status_code, 403)
        self.assertEqual(self.client.post(self.path, data, HTTP_X_DISCUSSION_OWNER=str(self.user.pk)).json()["likes"], 1)

    def test_newest_reply_first_and_composer_closed(self):
        for i in range(14):
            self.send("comment", content=f"Strategy {i}")
        response = self.client.get(self.thread)
        self.assertContains(response, '<details class="gh-reply">')
        self.assertEqual(response.context["entries"][0].content, "Strategy 13")
        self.assertEqual(response.context["topic"].replies, 14)
        self.assertEqual(self.send("comment", content="   ").status_code, 400)
        self.assertEqual(CommunityComment.objects.count(), 14)
