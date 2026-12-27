
import json

from app.database import SessionLocal
from app.auth import create_token
from app.models import User, new_id


def main():

    with SessionLocal() as db:

        admin = User(
            id=new_id(),
            role="admin",
            capacity=0
        )

        db.add(admin)
        db.commit()

        print(
            json.dumps({
                "id": admin.id,
                "role": admin.role,
                "token": create_token(admin)
            })
        )


if __name__ == "__main__":

    main()
