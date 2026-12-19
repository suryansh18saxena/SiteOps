from django.contrib.auth.password_validation import validate_password
from django.contrib.auth.validators import UnicodeUsernameValidator
from django.core.exceptions import ValidationError as DjangoValidationError
from django_otp.plugins.otp_totp.models import TOTPDevice
from rest_framework import serializers

from .models import User, Workspace


class WorkspaceSerializer(serializers.Serializer):
    """``{"id", "name"}``; ``name`` is 1-100 characters after trimming."""

    id = serializers.IntegerField(read_only=True)
    name = serializers.CharField(trim_whitespace=False)

    def validate_name(self, value: str) -> str:
        return _validated_workspace_name(value)

    def update(self, instance: Workspace, validated_data):
        instance.name = validated_data["name"]
        instance.save(update_fields=["name"])
        return instance


class UserSerializer(serializers.ModelSerializer):
    two_factor_enabled = serializers.SerializerMethodField()
    workspace = serializers.SerializerMethodField()

    class Meta:
        model = User
        fields = [
            "id", "username", "email", "role", "is_active", "last_login", "date_joined",
            "two_factor_enabled", "workspace",
        ]
        read_only_fields = fields

    def get_two_factor_enabled(self, user) -> bool:
        return TOTPDevice.objects.filter(user=user, confirmed=True).exists()

    def get_workspace(self, user) -> dict | None:
        if user.workspace_id is None:
            return None
        return {"id": user.workspace_id, "name": user.workspace.name}


def _validated_workspace_name(value: str) -> str:
    value = value.strip()
    if not value:
        raise serializers.ValidationError("This field may not be blank.")
    if len(value) > 100:
        raise serializers.ValidationError("Ensure this field has no more than 100 characters.")
    return value


def _validated_new_username(value: str) -> str:
    """Usernames are global (login is by username) and unique regardless of case."""
    if User.objects.filter(username__iexact=value).exists():
        raise serializers.ValidationError("A user with that username already exists.")
    return value


def _validated_password(value: str, user=None) -> str:
    try:
        validate_password(value, user=user)
    except DjangoValidationError as exc:
        raise serializers.ValidationError(list(exc.messages))
    return value


class UserCreateSerializer(serializers.ModelSerializer):
    password = serializers.CharField(write_only=True, trim_whitespace=False)

    class Meta:
        model = User
        fields = ["username", "email", "role", "password"]
        extra_kwargs = {"email": {"required": False, "allow_blank": True}}

    def validate_username(self, value):
        return _validated_new_username(value)

    def validate_password(self, value):
        return _validated_password(value)

    def create(self, validated_data):
        # The view passes `workspace` (the creating admin's) through save().
        password = validated_data.pop("password")
        user = User(**validated_data)
        user.set_password(password)
        user.save()
        return user


class UserUpdateSerializer(serializers.Serializer):
    """Admin edit of another account. Every field is optional."""

    email = serializers.EmailField(required=False, allow_blank=True)
    role = serializers.ChoiceField(choices=User.Role.choices, required=False)
    is_active = serializers.BooleanField(required=False)
    password = serializers.CharField(required=False, trim_whitespace=False)
    reset_two_factor = serializers.BooleanField(required=False, default=False)

    def validate_password(self, value):
        return _validated_password(value, user=self.context.get("target"))


class ChangePasswordSerializer(serializers.Serializer):
    current_password = serializers.CharField(trim_whitespace=False)
    new_password = serializers.CharField(trim_whitespace=False)

    def validate_new_password(self, value):
        return _validated_password(value, user=self.context["request"].user)


class LoginSerializer(serializers.Serializer):
    username = serializers.CharField()
    password = serializers.CharField(trim_whitespace=False)
    otp_token = serializers.CharField(required=False, allow_blank=True, default="")


class OTPVerifySerializer(serializers.Serializer):
    token = serializers.CharField()


class ReauthSerializer(serializers.Serializer):
    password = serializers.CharField(required=False, allow_blank=True, trim_whitespace=False, default="")
    otp_token = serializers.CharField(required=False, allow_blank=True, default="")

    def validate(self, attrs):
        if not attrs.get("password") and not attrs.get("otp_token"):
            raise serializers.ValidationError("Provide either password or otp_token.")
        return attrs


class SignupSerializer(serializers.Serializer):
    """Public sign-up: a new workspace plus its first (admin) user."""

    # max_length is checked after trimming, in validate_workspace_name.
    workspace_name = serializers.CharField(trim_whitespace=False)
    username = serializers.CharField(
        max_length=150, validators=[UnicodeUsernameValidator()], trim_whitespace=False
    )
    email = serializers.EmailField()
    password = serializers.CharField(write_only=True, trim_whitespace=False)

    def validate_workspace_name(self, value):
        return _validated_workspace_name(value)

    def validate_username(self, value):
        return _validated_new_username(value)

    def validate(self, attrs):
        # Run the password validators against the would-be user, so that
        # UserAttributeSimilarityValidator can reject "password == username".
        candidate = User(username=attrs["username"], email=attrs["email"])
        try:
            validate_password(attrs["password"], user=candidate)
        except DjangoValidationError as exc:
            raise serializers.ValidationError({"password": list(exc.messages)})
        return attrs
