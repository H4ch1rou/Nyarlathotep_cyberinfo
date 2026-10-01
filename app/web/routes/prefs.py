from fastapi import APIRouter, Depends, Form, HTTPException, Response
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import THEMES, User
from app.security.deps import current_user

router = APIRouter(prefix="/prefs")


@router.post("/theme")
def set_theme(
    theme: str = Form(...),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    if theme not in THEMES:
        raise HTTPException(status_code=400, detail="Tema inválido")
    db_user = db.get(User, user.id)
    db_user.theme = theme
    db.commit()
    return Response(status_code=204)
