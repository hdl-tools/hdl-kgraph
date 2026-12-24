// #576: each `m` is driven on ca by a call of a task in pkg.sv and read on cb.
module in_skipped_return(input logic ca, cb, d, en, output logic q);
  import pk::*;
  logic m;
  always_ff @(posedge ca) skipped_return(m, d);
  always_ff @(posedge cb) q <= m;
endmodule

module in_skipped_call(input logic ca, cb, d, en, output logic q);
  import pk::*;
  logic m;
  always_ff @(posedge ca) skipped_call(m, d);
  always_ff @(posedge cb) q <= m;
endmodule

module in_skipped_delay(input logic ca, cb, d, en, output logic q);
  import pk::*;
  logic m;
  always_ff @(posedge ca) skipped_delay(m, d);
  always_ff @(posedge cb) q <= m;
endmodule

module in_skipped_nonblocking(input logic ca, cb, d, en, output logic q);
  import pk::*;
  logic m;
  always_ff @(posedge ca) skipped_nonblocking(m, d);
  always_ff @(posedge cb) q <= m;
endmodule

module in_skipped_read_back(input logic ca, cb, d, en, output logic q);
  import pk::*;
  logic m;
  always_ff @(posedge ca) skipped_read_back(m, d);
  always_ff @(posedge cb) q <= m;
endmodule

module in_skipped_variable(input logic ca, cb, d, en, output logic q);
  import pk::*;
  logic m;
  always_ff @(posedge ca) skipped_variable(m, d);
  always_ff @(posedge cb) q <= m;
endmodule

module by_return(input logic ca, cb, d, en, output logic q);
  import pk::*;
  logic m;
  always_ff @(posedge ca) returns(m, d);
  always_ff @(posedge cb) q <= m;
endmodule

module by_expression(input logic ca, cb, d, en, output logic q);
  import pk::*;
  logic m;
  always_ff @(posedge ca) plain(m, d & en);
  always_ff @(posedge cb) q <= m;
endmodule

module by_name(input logic ca, cb, d, en, output logic q);
  logic m;
  always_ff @(posedge ca) pk::returns(.i(d), .o(m));
  always_ff @(posedge cb) q <= m;
endmodule

module from_comb(input logic ca, cb, d, en, output logic q);
  import pk::*;
  logic m;
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  always_comb plain(m, a_q);
  always_ff @(posedge cb) q <= m;
endmodule

module by_function(input logic ca, cb, d, en, output logic q);
  import pk::*;
  logic m;
  always_ff @(posedge ca) put(m, d);
  always_ff @(posedge cb) q <= m;
endmodule

module by_function_comb(input logic ca, cb, d, en, output logic q);
  import pk::*;
  logic m;
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  always_comb put(m, a_q);
  always_ff @(posedge cb) q <= m;
endmodule

module in_expression(input logic ca, cb, d, en, output logic q);
  logic m;
  logic k;
  always_ff @(posedge ca) k <= pk::also(m, d);
  always_ff @(posedge cb) q <= m;
endmodule

module in_a_task(input logic ca, cb, d, en, output logic q);
  import pk::*;
  logic m;
  task launch();
    returns(m, d);
  endtask
  always_ff @(posedge ca) launch();
  always_ff @(posedge cb) q <= m;
endmodule

module two_imports(input logic ca, cb, d, en, output logic q);
  import pk::*;
  import pj::*;
  logic m;
  always_ff @(posedge ca) plain(m, d);
  always_ff @(posedge cb) q <= m;
endmodule

// Synchronizers of `a_q`.
module with_display(input logic ca, cb, d, en, output logic q);
  import pk::*;
  logic a_q, s1, s2;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) begin
    sync_display(a_q, s1, s2);
    q <= s2;
  end
endmodule

module with_return(input logic ca, cb, d, en, output logic q);
  import pk::*;
  logic a_q, s1, s2;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) begin
    sync_return(a_q, s1, s2);
    q <= s2;
  end
endmodule

module with_override(input logic ca, cb, d, en, output logic q);
  import pk::*;
  logic a_q, s1, s2;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) begin
    sync_override(a_q, en, s1, s2);
    q <= s2;
  end
endmodule
