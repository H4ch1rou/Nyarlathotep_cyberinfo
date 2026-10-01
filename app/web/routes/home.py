from fastapi import APIRouter, Depends, Request

from app.models import User
from app.security.deps import current_user
from app.web.templating import render

router = APIRouter()


@router.get("/")
def index(request: Request, user: User = Depends(current_user)):
    return render(request, "home.html")
