set_directive_array_partition -type cyclic -factor 2 -dim 1 "matmul" row
set_directive_array_partition -type complete -dim 1 "matmul" sum
set_directive_loop_tripcount -min 1 -max 8 "matmul/ROWS"
set_directive_pipeline -II 1 "matmul/LOAD"
set_directive_pipeline -II 1 "matmul/TERMS"
set_directive_dependence -variable sum -type inter -dependent false "matmul/TERMS"
set_directive_unroll "matmul/COLUMNS"
set_directive_pipeline -II 2 "matmul/STORE"
