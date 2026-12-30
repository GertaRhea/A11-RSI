"""Bounded draft/debug/improve search over candidate programs.

This is a small AIDE-style policy, not a reproduction of AIDE or an MCTS agent.
Selection costs no extra model calls and uses development results only.
"""
import math


class TreeSearchPolicy:
    def __init__(self, min_drafts=2, max_debug_depth=2):
        self.min_drafts = min_drafts
        self.max_debug_depth = max_debug_depth

    def select(self, history, task):
        children = {node['attempt']: 0 for node in history}
        for node in history:
            parent = node.get('parent_attempt')
            if parent in children:
                children[parent] += 1
        roots = [node for node in history if node.get('parent_attempt') is None]
        valid = [node for node in history if node['status'] == 'valid'
                 and isinstance(node.get(task.metric_key), (int, float))
                 and math.isfinite(node[task.metric_key])]
        failed = [node for node in history if node['status'] in {
            'generation_failed', 'execution_failed', 'execution_timeout', 'grading_failed'
        } and children[node['attempt']] == 0
            and node.get('debug_depth', 0) < self.max_debug_depth]

        parent = None
        if len(roots) < self.min_drafts:
            action, reason = 'draft', 'initial_root_drafts'
        elif failed and (not valid or (len(history) - self.min_drafts) % 2 == 0):
            parent = max(failed, key=lambda node: node['attempt'])
            action, reason = 'repair', 'bounded_failed_leaf_repair'
        elif valid:
            sign = 1 if task.settings['metric']['lower_is_better'] else -1
            parent = min(valid, key=lambda node: (
                children[node['attempt']], sign * node[task.metric_key], node['attempt']))
            action, reason = 'improve', 'least_expanded_valid_then_best_metric'
        elif failed:
            parent = max(failed, key=lambda node: node['attempt'])
            action, reason = 'repair', 'remaining_failed_leaf'
        else:
            action, reason = 'draft', 'no_expandable_node_start_new_root'
        return {
            'action': action, 'parent_attempt': parent['attempt'] if parent else None,
            'reason': reason, 'root_count': len(roots), 'child_counts': children,
            'valid_nodes': [node['attempt'] for node in valid],
            'repairable_nodes': [node['attempt'] for node in failed],
        }


def tree_snapshot(history, task, policy, best):
    nodes = []
    for node in history:
        nodes.append({key: node.get(key) for key in (
            'attempt', 'parent_attempt', 'action', 'depth', 'debug_depth', 'status',
            task.metric_key, 'directory', 'code_sha256', 'error',
            'model_seconds', 'execution_seconds', 'selection')})
    return {
        'policy': 'bounded-draft-debug-improve-v1',
        'min_drafts': policy.min_drafts, 'max_debug_depth': policy.max_debug_depth,
        'metric': task.settings['metric'],
        'best_attempt': best['attempt'] if best else None,
        'roots': [n['attempt'] for n in nodes if n['parent_attempt'] is None],
        'nodes': nodes,
        'edges': [{'parent': n['parent_attempt'], 'child': n['attempt'], 'action': n['action']}
                  for n in nodes if n['parent_attempt'] is not None],
    }
