-- Signals and ports named like an object of a standard library (#624), which
-- the grammar has words of their own for. `error` is launched by ca; the tests
-- replace the line `m <= error;` and the names.
library ieee;
use ieee.std_logic_1164.all;
entity stage is
  port (ck, input : in std_logic; output : out std_logic);
end entity;
architecture rtl of stage is
begin
  process (ck) begin
    if rising_edge(ck) then
      output <= input;
    end if;
  end process;
end architecture;

library ieee;
use ieee.std_logic_1164.all;
entity top is
  port (ca, cb, d, en : in std_logic; q, p : out std_logic);
end entity;
architecture rtl of top is
  signal error : std_logic;
  signal m, n : std_logic;
  signal w : std_logic_vector(1 downto 0);
begin
  process (ca) begin
    if rising_edge(ca) then
      error <= d;
    end if;
  end process;
  m <= error;
  process (cb) begin
    if rising_edge(cb) then
      q <= m;
    end if;
  end process;
end architecture;
