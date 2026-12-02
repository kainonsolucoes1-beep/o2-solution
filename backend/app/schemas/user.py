from uuid import UUID
from pydantic import BaseModel, EmailStr, computed_field
from typing import Optional, Literal
from datetime import datetime, date

ContractType = Literal["clt", "estagiario"]

class UserRegister(BaseModel):
    email: EmailStr
    username: str
    password: str
    first_name: Optional[str] = None

class UserLogin(BaseModel):
    email: EmailStr
    password: str

class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    must_change_password: bool = False
    role: Optional[str] = None

class UserResponse(BaseModel):
    id: UUID
    email: str
    username: str
    first_name: Optional[str]
    role: str = "usuario"
    created_at: datetime
    hire_date: Optional[date] = None
    must_change_password: bool = False
    is_campanha_operador: bool = False
    # "visualizar como" (staging apenas): real_role vem preenchido só quando
    # `role` está sobrescrito por um preview; is_staging avisa o front pra
    # mostrar o seletor.
    real_role: Optional[str] = None
    is_staging: bool = False

    class Config:
        from_attributes = True


class PreviewRoleRequest(BaseModel):
    role: Optional[str] = None


class ChangePasswordRequest(BaseModel):
    current_password: str
    new_password: str


class OperatorInfo(BaseModel):
    id: UUID
    name: str


class UserAdminCreate(BaseModel):
    email: EmailStr
    username: str
    first_name: Optional[str] = None
    role: str = "usuario"
    team: Optional[str] = None
    contract_type: ContractType = "clt"
    birth_date: Optional[date] = None
    phone: Optional[str] = None
    cpf: Optional[str] = None
    hire_date: Optional[date] = None


class UserAdminUpdate(BaseModel):
    role: Optional[str] = None
    team: Optional[str] = None
    contract_type: Optional[ContractType] = None
    is_active: Optional[bool] = None
    first_name: Optional[str] = None
    email: Optional[EmailStr] = None
    username: Optional[str] = None
    password: Optional[str] = None
    birth_date: Optional[date] = None
    phone: Optional[str] = None
    cpf: Optional[str] = None
    hire_date: Optional[date] = None
    termination_date: Optional[date] = None
    horario_estendido: Optional[bool] = None
    acesso_externo_liberado: Optional[bool] = None
    is_campanha_operador: Optional[bool] = None
    pode_editar_scripts: Optional[bool] = None


class UserAdminResponse(BaseModel):
    id: UUID
    email: str
    username: str
    first_name: Optional[str]
    role: str
    team: Optional[str]
    contract_type: str = "clt"
    is_active: bool
    must_change_password: bool
    created_at: datetime
    birth_date: Optional[date]
    phone: Optional[str]
    cpf: Optional[str]
    hire_date: Optional[date]
    termination_date: Optional[date]
    horario_estendido: bool = False
    acesso_externo_liberado: bool = False
    is_campanha_operador: bool = False
    pode_editar_scripts: bool = False
    # último login bem-sucedido (preenchido só na listagem de /admin/users)
    last_login_at: Optional[datetime] = None

    class Config:
        from_attributes = True

    @computed_field
    @property
    def idade(self) -> Optional[int]:
        if not self.birth_date:
            return None
        today = date.today()
        anos = today.year - self.birth_date.year
        if (today.month, today.day) < (self.birth_date.month, self.birth_date.day):
            anos -= 1
        return anos


class UserAdminCreateResponse(UserAdminResponse):
    temp_password: str
