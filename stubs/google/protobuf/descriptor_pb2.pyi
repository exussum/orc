class _Fields:
    def add(self, *, name: str, number: int) -> FieldDescriptorProto: ...

class _Message:
    field: _Fields

class _Messages:
    def add(self, *, name: str) -> _Message: ...

class FieldDescriptorProto:
    TYPE_INT64: int
    TYPE_STRING: int
    TYPE_BYTES: int
    TYPE_MESSAGE: int
    LABEL_REPEATED: int
    LABEL_OPTIONAL: int
    label: int
    type: int
    type_name: str

class FileDescriptorProto:
    message_type: _Messages
    def __init__(self, *, name: str, package: str, syntax: str) -> None: ...
