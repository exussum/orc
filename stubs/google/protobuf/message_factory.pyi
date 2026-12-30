from collections.abc import Sequence

from google.protobuf.descriptor_pb2 import FileDescriptorProto

def GetMessages(file_protos: Sequence[FileDescriptorProto]) -> dict[str, type[object]]: ...
