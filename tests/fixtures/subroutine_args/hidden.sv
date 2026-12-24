// #510: a_q crosses clk_a -> clk_b, and is written through q1. An argument of a
// skipped `ifdef branch gave q1 its direction, or took its place.

// q1 is an output, as y1 is.
module inherits_named (
    input logic clk_a, input logic clk_b, input logic d, output logic r
);
  logic a_q, y;
  task automatic t (
      input logic x,
      output logic y1,
`ifdef DBG
      input logic dbg,
`endif
      q1
  );
    y1 = x;
    q1 = x;
  endtask
  always_ff @(posedge clk_a) t(.x(d), .y1(y), .q1(a_q));
  always_ff @(posedge clk_b) r <= a_q;
endmodule

module inherits_ordered (
    input logic clk_a, input logic clk_b, input logic d, output logic r
);
  logic a_q, y;
  task automatic t (
      input logic x,
      output logic y1,
`ifdef DBG
      input logic dbg,
`endif
      q1
  );
    y1 = x;
    q1 = x;
  endtask
  always_ff @(posedge clk_a) t(d, y, a_q);
  always_ff @(posedge clk_b) r <= a_q;
endmodule

// a_q met dbg.
module written_ordered (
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
  always_ff @(posedge clk_a) t(d, y, a_q);
  always_ff @(posedge clk_b) r <= a_q;
endmodule

module old_style (
    input logic clk_a, input logic clk_b, input logic d, output logic r
);
  logic a_q, y;
  task automatic t;
    input x;
    output y1;
`ifdef DBG
    input dbg;
`endif
    output q1;
    y1 = x;
    q1 = x;
  endtask
  always_ff @(posedge clk_a) t(d, y, a_q);
  always_ff @(posedge clk_b) r <= a_q;
endmodule

module func (
    input logic clk_a, input logic clk_b, input logic d, output logic r
);
  logic a_q, y;
  function automatic logic t (
      input logic x,
      output logic y1,
`ifdef DBG
      input logic dbg,
`endif
      q1
  );
    y1 = x;
    q1 = x;
    return x;
  endfunction
  always_ff @(posedge clk_a) y <= t(d, y, a_q);
  always_ff @(posedge clk_b) r <= a_q;
endmodule

module void_func (
    input logic clk_a, input logic clk_b, input logic d, output logic r
);
  logic a_q, y;
  function automatic void t (
      input logic x,
      output logic y1,
`ifdef DBG
      input logic dbg,
`endif
      output logic q1
  );
    y1 = x;
    q1 = x;
  endfunction
  always_ff @(posedge clk_a) t(d, y, a_q);
  always_ff @(posedge clk_b) r <= a_q;
endmodule

// The conditional is in the call only.
module call_only (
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
  always_ff @(posedge clk_a) t(
`ifdef DBG
      d,
`endif
      d, y, a_q);
  always_ff @(posedge clk_b) r <= a_q;
endmodule

module call_pair (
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
  always_ff @(posedge clk_a) t(
`ifdef DBG
      1'b0,
`else
      d,
`endif
      y, a_q);
  always_ff @(posedge clk_b) r <= a_q;
endmodule
