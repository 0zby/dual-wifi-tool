from statistics import median

class Tuner:
    """Try a 10-point step, then compare two busy 30-second windows."""
    def __init__(self):
        self.samples = []
        self.base = None
        self.direction = 10

    def sample(self, speed, weight):
        if speed < 10:
            self.samples.clear()
            if self.base:
                old, _ = self.base
                self.base = None
                return old
            return
        self.samples.append(speed)
        if len(self.samples) < 30:
            return
        score = median(self.samples)
        self.samples.clear()
        if self.base:
            old, previous = self.base
            self.base = None
            if score < previous * 1.05:
                self.direction *= -1
                return old
            return
        if not 10 <= weight+self.direction <= 90:
            self.direction *= -1
        self.base = weight, score
        return max(10, min(90, weight+self.direction))
