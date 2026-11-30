"""Wait for storage and initialize the private application bucket before readiness."""
import time

from backend.infrastructure.file_storage import S3FileStorage


def main() -> None:
    for attempt in range(60):
        try:
            S3FileStorage()
            print("Private application bucket ready")
            return
        except Exception:
            if attempt == 59:
                raise RuntimeError("Object storage did not become ready") from None
            time.sleep(2)


if __name__ == "__main__":
    main()
