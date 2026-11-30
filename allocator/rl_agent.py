"""Q-learning agent (PDF section 7), generalized to the 6-slice state and the
12-action space in sim.py. State = the six slice loads + backhaul, each
discretized into 4 levels; the Q-table is a sparse dict keyed by that tuple.
"""
import random
from sim import ACTIONS

BINS = [0.0, 0.25, 0.5, 0.75, 1.0]


def discretize(state_vec):
    levels = []
    for v in state_vec:
        b = 0
        for i, edge in enumerate(BINS):
            if v >= edge:
                b = i
        levels.append(min(b, 3))
    return tuple(levels)


class QLearningAgent:
    def __init__(self, seed=None, alpha=0.1, gamma=0.9,
                 epsilon=1.0, epsilon_min=0.05, epsilon_decay=0.995):
        self.rng = random.Random(seed)
        self.alpha, self.gamma = alpha, gamma
        self.epsilon, self.epsilon_min, self.epsilon_decay = epsilon, epsilon_min, epsilon_decay
        self.q = {}                       # state tuple -> list of Q-values (one per action)

    def _row(self, state):
        return self.q.setdefault(state, [0.0] * len(ACTIONS))

    def pick_action(self, state, allowed):
        row = self._row(state)
        if self.rng.random() < self.epsilon:
            return self.rng.choice(allowed)
        return max(allowed, key=lambda i: (row[i], -i))   # ties -> lowest index

    def greedy_action(self, state, allowed):
        row = self._row(state)
        return max(allowed, key=lambda i: (row[i], -i))

    def learn(self, state, action, reward, next_state):
        row = self._row(state)
        best_next = max(self._row(next_state))
        row[action] += self.alpha * (reward + self.gamma * best_next - row[action])
        if self.epsilon > self.epsilon_min:
            self.epsilon = max(self.epsilon_min, self.epsilon * self.epsilon_decay)
