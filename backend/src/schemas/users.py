from pydantic import BaseModel, EmailStr, Field


class UserRegisterSchema(BaseModel):
    """Схема для данных регистрации нового пользователя."""
    first_name: str = Field(..., min_length=1, max_length=100)
    last_name: str = Field(..., min_length=1, max_length=100)
    email: EmailStr
    password: str = Field(..., min_length=8, max_length=255)


class UserLoginSchema(BaseModel):
    """Схема для данных аутентификации пользователя."""
    email: EmailStr
    password: str = Field(..., min_length=8, max_length=255)


class EmailVerifySchema(BaseModel):
    """Схема для подтверждения электронной почты пользователя."""
    email: EmailStr
    code: str


class ForgotPasswordRequestSchema(BaseModel):
    """Схема для запроса сброса пароля по email."""
    email: EmailStr


class ResetPasswordRequestSchema(BaseModel):
    """Схема для сброса пароля с использованием кода."""
    email: EmailStr
    code: str
    new_password: str = Field(..., min_length=8, max_length=255)


class RefreshTokenRequestSchema(BaseModel):
    """Схема для запроса обновления токена доступа."""
    refresh_token: str


class EmailOnlySchema(BaseModel):
    """Схема, содержащая только адрес электронной почты."""
    email: EmailStr


class TokenResponseSchema(BaseModel):
    """Схема ответа при успешной аутентификации/подтверждении почты."""
    access_token: str
    token_type: str = "bearer"
    refresh_token: str


class MsgSchema(BaseModel):
    """Универсальная схема для сообщений об успешном выполнении или ошибке."""
    msg: str


class FeedbackSchema(BaseModel):
    """Схема для формы обратной связи."""
    message: str = Field(..., min_length=10, max_length=2000)
    reply_email: EmailStr | None = None
    page: str | None = Field(None, max_length=500)
    form_token: str = Field(..., min_length=43, max_length=43)
    company_website: str = Field(default="", max_length=2048)


class FeedbackTokenSchema(BaseModel):
    token: str
    expires_in: int
