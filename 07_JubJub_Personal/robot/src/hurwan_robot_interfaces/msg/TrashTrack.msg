# Identity and classification
uint64 track_id
int32 class_id
string class_name
float32 confidence

# Last valid camera observation (original RGB pixels, meters)
int32[4] bbox
float32 depth_m
float32 depth_sample_ratio

# Position in the array header's coordinate frame (odom)
geometry_msgs/Point position

# True when a valid 3D observation matched this track in this frame
bool observed
builtin_interfaces/Time last_seen
