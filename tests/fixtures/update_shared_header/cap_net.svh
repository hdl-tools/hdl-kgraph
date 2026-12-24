  // The net between the two processes is the header's own.
  logic h_q;
  always_ff @(posedge clk_a) h_q <= a_q;
  always_ff @(posedge clk_b) q <= h_q;
