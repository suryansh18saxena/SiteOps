from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from django_otp.plugins.otp_totp.models import TOTPDevice
from rest_framework import serializers

from .models import User


class UserSerializer(serializers.ModelSerializer):
    two_factor_enabled = serializers.SerializerMethodField()

    class Meta:
        model = User
        fields = ["id", "username", "email", "role", "is_active", "last_login", "date_joined", "two_factor_enabled"]
        read_only_fields = fields

    def get_two_factor_enabled(self, user) -> bool:
        return TOTPDevice.objects.filter(user=user, confirmed=True).exists()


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

    def validate_password(self, value):
        return _validated_password(value)

    def create(self, validated_data):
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
