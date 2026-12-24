// Crossings that need FPGA: only the task or function of its branch makes them (#575).
module drives(input logic ca, cb, d, output logic q);
  logic m;
`ifdef FPGA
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

module drives_argument(input logic ca, cb, d, output logic q);
  logic m, n;
`ifdef FPGA
  task load(output logic o, input logic i);
    o = i;
  endtask
`else
  task load(input logic i, output logic o);
    o = i;
  endtask
`endif
  always_ff @(posedge ca) load(m, n);
  always_ff @(posedge cb) q <= m;
endmodule

module reads_skipped(input logic ca, cb, d, output logic q);
  logic a_q;
`ifdef FPGA
  function logic pick();
    return a_q;
  endfunction
`else
  function logic pick();
    return d;
  endfunction
`endif
  wire w = pick();
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) q <= w;
endmodule

module nested_skipped(input logic ca, cb, d, output logic q);
  logic m;
`ifdef FPGA
  task load();
    m <= d;
  endtask
`else
  task load();
  endtask
`endif
  task outer();
    load();
  endtask
  always_ff @(posedge ca) outer();
  always_ff @(posedge cb) q <= m;
endmodule

// `d_q` is only written in the one, and read in the other.
module swaps(input logic ca, cb, d, output logic q);
  logic a_q, n;
`ifdef FPGA
  task load(input logic i, output logic o);
    o = i;
  endtask
`else
  task load(output logic i, input logic o);
    i = o;
  endtask
`endif
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) load(a_q, n);
endmodule

// The only declaration: the code needs FPGA.
module only_one(input logic ca, cb, d, output logic q);
  logic m;
`ifdef FPGA
  task load();
    m <= d;
  endtask
`endif
  always_ff @(posedge ca) load();
  always_ff @(posedge cb) q <= m;
endmodule
