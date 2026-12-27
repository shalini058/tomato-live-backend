import asyncio

from contextlib import asynccontextmanager
from threading import Event, Thread

from app.main import app
from app.dispatch import (
    router as dispatch_router,
    run_dispatch_worker
)
from app.tracking import router as tracking_router
from app.support import router as support_router


original_lifespan = app.router.lifespan_context


@asynccontextmanager
async def runtime_lifespan(application):

    async with original_lifespan(application):

        stop_event = Event()

        worker = Thread(
            target=run_dispatch_worker,
            args=(stop_event,),
            name="dispatch-worker",
            daemon=True
        )

        worker.start()

        try:

            yield

        finally:

            stop_event.set()

            await asyncio.to_thread(worker.join)


app.router.lifespan_context = runtime_lifespan

app.include_router(dispatch_router)
app.include_router(tracking_router)
app.include_router(support_router)