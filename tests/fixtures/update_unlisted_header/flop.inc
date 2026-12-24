// No synchronizer: an unsafe crossing.
always_ff @(posedge cb) q <= a_q;
