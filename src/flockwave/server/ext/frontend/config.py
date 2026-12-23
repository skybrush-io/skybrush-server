"""Configuration model of the `frontend` extension."""

from pydantic import BaseModel, Field

__all__ = ("FrontendConfig",)


class FrontendConfig(BaseModel):
    """Configuration model for the frontend extension."""

    path: str = Field(
        default="",
        title="Static files folder",
        description=(
            "Folder containing a custom frontend with an index.html file. Leave "
            "it empty to serve the built-in index page."
        ),
    )

    route: str = Field(
        default="/app",
        title="Route",
        description="URL path where the frontend is served.",
    )
