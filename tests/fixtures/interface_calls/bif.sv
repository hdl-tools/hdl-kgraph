interface bif (
    input logic ck
);
  logic d, r;
  task put(input logic a);
    d <= a;
  endtask
  function logic get();
    return d;
  endfunction
  clocking cb0 @(posedge ck);
    input d;
    output e = r;
  endclocking
  modport m(import put, import get, clocking cb0);
endinterface
