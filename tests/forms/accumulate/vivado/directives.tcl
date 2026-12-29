set_directive_interface -mode m_axi -offset slave -bundle data -depth 64 "accumulate" data
set_directive_interface -mode s_axilite "accumulate" data
set_directive_interface -mode m_axi -offset slave -bundle sums -depth 64 "accumulate" sums
set_directive_interface -mode s_axilite "accumulate" sums
set_directive_interface -mode s_axilite "accumulate" n
set_directive_interface -mode s_axilite "accumulate" return
set_directive_pipeline -II 1 "accumulate/FETCH"
set_directive_loop_tripcount -min 1 -max 64 "accumulate/FETCH"
set_directive_pipeline -II 1 "accumulate/ADD"
set_directive_loop_tripcount -min 1 -max 64 "accumulate/ADD"
