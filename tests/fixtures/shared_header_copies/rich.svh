  // A width, a task, a generate block with a flop and a net of its own, and an
  // instance array.
  localparam int W = 2;
  task take(input logic v);
    t_q <= v;
  endtask
  always_ff @(posedge clk_b) take(a_q);
  generate
    if (EN) begin : g
      logic [W-1:0] g_q;
      always_ff @(posedge clk_a) g_q <= {W{d}};
      ff u_ff [W-1:0] (.clk(clk_b), .d(g_q), .q());
    end
  endgenerate
