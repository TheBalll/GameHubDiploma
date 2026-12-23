from django import forms
from django.contrib.auth.models import User
from .models import Review, LibraryEntry, UserProfile

class ReviewForm(forms.ModelForm):
    class Meta:
        model = Review

        fields = [
            'rating',
            'comment'
        ]


class LibraryEntryForm(forms.ModelForm):
    class Meta:
        model = LibraryEntry
        fields = ['status']

class UserEditForm(forms.ModelForm):
    class Meta:
        model = User
        fields = ['username']

        widgets = {
            'username': forms.TextInput(attrs={
                'placeholder': 'Enter your username'
            })
        }


class UserProfileForm(forms.ModelForm):
    class Meta:
        model = UserProfile
        fields = ['profile_name', 'bio', 'avatar']

        widgets = {
            'profile_name': forms.TextInput(attrs={
                'placeholder': 'Enter your profile name'
            }),
            'bio': forms.Textarea(attrs={
                'rows': 4,
                'placeholder': 'Tell us about yourself...'
            })
        }

class AccountEmailForm(forms.Form):
    email = forms.EmailField(max_length=254, widget=forms.EmailInput(attrs={"autocomplete": "email"}))
    password = forms.CharField(label="Current password", strip=False,
                               widget=forms.PasswordInput(attrs={"autocomplete": "current-password"}))

    def __init__(self, user, *args, **kwargs):
        self.user = user
        super().__init__(*args, initial={"email": user.email}, **kwargs)

    def clean_password(self):
        password = self.cleaned_data["password"]
        if not self.user.check_password(password):
            raise forms.ValidationError("Check your current password.")
        return password
