set_directive_interface -mode axis "stages" in
set_directive_interface -mode axis "stages" out
set_directive_interface -mode s_axilite "stages" gain
set_directive_interface -mode s_axilite "stages" return
set_directive_dataflow "stages"
set_directive_stream -depth 4 "stages" scaled
set_directive_stream -depth 2 "stages" smoothed
set_directive_pipeline -II 1 "scale/SCALE"
set_directive_loop_tripcount -min 32 -max 32 "scale/SCALE"
set_directive_pipeline -II 1 "smooth/SMOOTH"
set_directive_pipeline -II 1 "limit/LIMIT"
