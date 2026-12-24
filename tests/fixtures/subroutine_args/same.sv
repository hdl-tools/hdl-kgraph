// #510: arguments that bound right before. a_q crosses clk_a -> clk_b.

module no_conditional (
    input logic clk_a, input logic clk_b, input logic d, output logic r
);
  logic a_q, y;
  task automatic t (
      input logic x,
      output logic y1,
      output logic q1
  );
    y1 = x;
    q1 = x;
  endtask
  always_ff @(posedge clk_a) t(d, y, a_q);
  always_ff @(posedge clk_b) r <= a_q;
endmodule

module written_named (
    input logic clk_a, input logic clk_b, input logic d, output logic r
);
  logic a_q, y;
  task automatic t (
      input logic x,
      output logic y1,
`ifdef DBG
      input logic dbg,
`endif
      output logic q1
  );
    y1 = x;
    q1 = x;
  endtask
  always_ff @(posedge clk_a) t(.x(d), .y1(y), .q1(a_q));
  always_ff @(posedge clk_b) r <= a_q;
endmodule

module last (
    input logic clk_a, input logic clk_b, input logic d, output logic r
);
  logic a_q, y;
  task automatic t (
      input logic x,
      output logic y1,
      output logic q1
`ifdef DBG
      , input logic dbg
`endif
  );
    y1 = x;
    q1 = x;
  endtask
  always_ff @(posedge clk_a) t(d, y, a_q);
  always_ff @(posedge clk_b) r <= a_q;
endmodule

module in_both (
    input logic clk_a, input logic clk_b, input logic d, output logic r
);
  logic a_q, y;
  task automatic t (
      input logic x,
      output logic y1,
`ifdef DBG
      input logic dbg,
`endif
      output logic q1
  );
    y1 = x;
    q1 = x;
  endtask
  always_ff @(posedge clk_a) t(d, y,
`ifdef DBG
      d,
`endif
      a_q);
  always_ff @(posedge clk_b) r <= a_q;
endmodule

module both_branches (
    input logic clk_a, input logic clk_b, input logic d, output logic r
);
  logic a_q, y;
  task automatic t (
      input logic x,
      output logic y1,
`ifdef DBG
      input logic q1
`else
      output logic q1
`endif
  );
    y1 = x;
    q1 = x;
  endtask
  always_ff @(posedge clk_a) t(d, y, a_q);
  always_ff @(posedge clk_b) r <= a_q;
endmodule

module both_branches_first (
    input logic clk_a, input logic clk_b, input logic d, output logic r
);
  logic a_q, y;
  task automatic t (
      input logic x,
      output logic y1,
`ifndef DBG
      output logic q1
`else
      input logic q1
`endif
  );
    y1 = x;
    q1 = x;
  endtask
  always_ff @(posedge clk_a) t(.x(d), .y1(y), .q1(a_q));
  always_ff @(posedge clk_b) r <= a_q;
endmodule

module blank (
    input logic clk_a, input logic clk_b, input logic d, output logic r
);
  logic a_q, y;
  task automatic t (
      input logic x,
      output logic y1,
      output logic q1
  );
    y1 = x;
    q1 = x;
  endtask
  always_ff @(posedge clk_a) t(d, , a_q);
  always_ff @(posedge clk_b) r <= a_q;
endmodule

// The task and its call are of a skipped branch, where dbg has its place.
module nested (
    input logic clk_a, input logic clk_b, input logic d, output logic r
);
  logic a_q, y;
`ifdef DBG
  task automatic t (
      input logic x,
      output logic y1,
`ifdef DBG
      input logic dbg,
`endif
      output logic q1
  );
    y1 = x;
    q1 = x;
  endtask
`endif
  always_ff @(posedge clk_a) begin
`ifdef DBG
    t(d, y, 1'b0, a_q);
`endif
  end
  always_ff @(posedge clk_b) r <= a_q;
endmodule
