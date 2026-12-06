"""Single-thread numerical libraries for every simulation of the tool.

A run is sequential: the BLAS and OpenMP pools of numpy and scipy only compete with the other runs (lot workers,
reference runs) and with the editor for the cores. Every process that simulates sets these variables before numpy
is imported: the lot and pilot workers and the reference runs in their environment, ``vtbench`` itself at the start
of the command line (``vtbench run`` simulates in its own process). Owner decision: always one thread.
"""

THREAD_ENV = {"OMP_NUM_THREADS": "1", "OPENBLAS_NUM_THREADS": "1", "MKL_NUM_THREADS": "1"}
