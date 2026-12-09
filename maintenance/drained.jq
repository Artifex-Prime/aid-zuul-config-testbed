# Zuul 14.3 tenant /status, after producers have been fenced.
def empty_heads:
  type == "array" and all(.[]; type == "array" and length == 0);

(.connection_event_queues | type == "object" and length > 0 and all(.[]; .length == 0))
and .trigger_event_queue.length == 0
and .management_event_queue.length == 0
and (.pipelines | type == "array" and length > 0 and all(.[];
  .trigger_events == 0 and .management_events == 0 and .result_events == 0
  and (.change_queues | type == "array" and all(.[]; .heads | empty_heads))))
