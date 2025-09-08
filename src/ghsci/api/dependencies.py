from typing import Optional

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

security = HTTPBearer(auto_error=False)


async def get_current_user(
    credentials: HTTPAuthorizationCredentials = Depends(security),
) -> Optional[str]:
    """
    Placeholder for user authentication.

    TODO: Implement JWT validation here. Currently returns None (no auth enforced).
    In future, decode token and return user_id or raise HTTPException(401, "Invalid credentials").

    Args:
        credentials: HTTP Bearer token from header.

    Returns:
        str: User ID if valid, None for placeholder.

    Raises:
        HTTPException: 401 if token invalid (future).
    """
    # Placeholder - no actual validation
    # TODO: Validate JWT token and return user_id
    # if credentials is None or not verify_token(credentials.credentials):
    #     raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail="Invalid authentication credentials")
    # return user_id
    return None  # Placeholder for future implementation
