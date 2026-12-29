set_directive_pipeline -II 1 "fir"
set_directive_array_partition -type complete -dim 1 "fir" line
set_directive_unroll "fir/SHIFT"
