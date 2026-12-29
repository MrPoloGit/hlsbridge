set_directive_interface -mode axis "split" in
set_directive_interface -mode axis "split" out
set_directive_interface -mode ap_ctrl_none "split" return
set_directive_inline -off "bits"
set_directive_unroll "bits/BITS"
set_directive_pipeline -II 1 "split/TAKE"
set_directive_loop_tripcount -min 1 -max 16 "split/TAKE"
