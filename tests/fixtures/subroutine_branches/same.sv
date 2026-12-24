// Tasks and functions that both branches of an `ifdef declare (#575). In each
// module the crossing goes from ca to cb, through what the one without FPGA does.
module skipped_first(input logic ca, cb, d, output logic q);
  logic m;
`ifdef FPGA
  task load();
  endtask
`else
  task load();
    m <= d;
  endtask
`endif
  always_ff @(posedge ca) load();
  always_ff @(posedge cb) q <= m;
endmodule

module selected_first(input logic ca, cb, d, output logic q);
  logic m;
`ifndef FPGA
  task load();
    m <= d;
  endtask
`else
  task load();
  endtask
`endif
  always_ff @(posedge ca) load();
  always_ff @(posedge cb) q <= m;
endmodule

module other_arguments(input logic ca, cb, d, output logic q);
  logic m;
`ifdef FPGA
  task load(input logic i, output logic o);
    o = i;
  endtask
`else
  task load(output logic o, input logic i);
    o = i;
  endtask
`endif
  always_ff @(posedge ca) load(m, d);
  always_ff @(posedge cb) q <= m;
endmodule

module reads(input logic ca, cb, d, output logic q);
  logic a_q;
`ifdef FPGA
  function logic pick();
    return d;
  endfunction
`else
  function logic pick();
    return a_q;
  endfunction
`endif
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) q <= pick();
endmodule

module reads_ifndef(input logic ca, cb, d, output logic q);
  logic a_q;
`ifndef FPGA
  function logic pick();
    return a_q;
  endfunction
`else
  function logic pick();
    return d;
  endfunction
`endif
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) q <= pick();
endmodule

// The call is in a subroutine that both compiles have.
module nested(input logic ca, cb, d, output logic q);
  logic m;
`ifdef FPGA
  task load();
  endtask
`else
  task load();
    m <= d;
  endtask
`endif
  task outer();
    load();
  endtask
  always_ff @(posedge ca) outer();
  always_ff @(posedge cb) q <= m;
endmodule

// Through an initializer, an `assign` and an instance port.
module in_assigns(input logic ca, cb, d, output logic q, q1, q2);
  logic a_q, b_q, c_q, w1;
`ifdef FPGA
  function logic pick(input logic x);
    return x;
  endfunction
`else
  function logic pick(input logic x);
    return x ^ a_q;
  endfunction
`endif
  wire w0 = pick(d);
  assign w1 = pick(d);
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) q <= w0;
  always_ff @(posedge cb) q1 <= w1;
endmodule

module chain(input logic ca, cb, d, output logic q);
  logic m;
`ifdef FPGA
  task load();
  endtask
`elsif ASIC
  task load();
  endtask
`else
  task load();
    m <= d;
  endtask
`endif
  always_ff @(posedge ca) load();
  always_ff @(posedge cb) q <= m;
endmodule

// A synchronizer in both branches.
module sync(input logic ca, cb, d, output logic q);
  logic a_q, m1;
`ifdef FPGA
  task sync2();
    m1 <= a_q;
    q <= m1;
  endtask
`else
  task sync2();
    q = m1;
    m1 = a_q;
  endtask
`endif
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) sync2();
endmodule
