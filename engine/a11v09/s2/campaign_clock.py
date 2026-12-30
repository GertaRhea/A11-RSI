"""Use elapsed boot time in-process; keep wall epoch deadlines on disk."""
import logging,math,time
from ..core import RestoreConflict

class ClockFault(RestoreConflict):
    pass

def elapsed():
    if hasattr(time,"CLOCK_BOOTTIME"):
        return time.clock_gettime(time.CLOCK_BOOTTIME)
    return time.monotonic()

class CampaignClock:
    def __init__(self,last,wall=None,monotonic=None):
        self.wall=time.time if wall is None else wall
        self.tick=elapsed if monotonic is None else monotonic
        self.anchor_tick=self.tick()
        raw=self.wall()
        if not all(map(math.isfinite,(raw,last,self.anchor_tick))):
            raise ClockFault("invalid clock sample")
        self.anchor=self.high=max(last,raw)
        self.warned=False
        self.max_gap=0.0

    def __call__(self):
        tick=self.tick()
        projected=self.anchor+(tick-self.anchor_tick)
        if not math.isfinite(projected) or projected<self.high:
            raise ClockFault("invalid elapsed time")
        self.high=projected
        gap=projected-self.wall()
        if math.isfinite(gap):
            self.max_gap=max(self.max_gap,abs(gap))
            if abs(gap)>=1 and not self.warned:
                logging.warning("Clock offset %.3fs; elapsed timer remains active",gap)
                self.warned=True
        return projected
